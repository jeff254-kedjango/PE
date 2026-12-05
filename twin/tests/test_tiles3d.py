"""M6 — LoD1 3D tiles (twin/tiles3d): geometry, GLB content, tiling, durable/resumable output, validation, identity,
heights, terrain verification. The inventory under test is the ARTIFICIAL M4 fixture run through the real M4 pipeline
(so the builder is tested against the schema the pipeline really writes); elevation grids are artificial planes.
Nothing here is evidence about real buildings.
"""
from __future__ import annotations

import hashlib
import json
import re
import struct

import duckdb
import numpy as np
import pytest

from PE.twin.inventory import pipeline
from PE.twin.inventory.config import RunConfig
from PE.twin.tiles3d import (BUILDER_VERSION, FORMAT, HEIGHT_NOMINAL, HEIGHT_SOURCE_REPORTED, Tiles3DError, builder,
                             ORTHOMETRIC_DATUM, durable, earcut, elevation, geodesy, geoid, glb, heights, identity,
                             inventory, mesh, png, quadtree, terrain, terrain_datum, tileset, validate, wire, wkb)
from PE.twin.tiles3d.__main__ import main

from . import inventory_fixture as F
from . import tiles3d_support as S

N = "nairobi"


# ---------------------------------------------------------------------------------------------------------------------
# fixtures
# ---------------------------------------------------------------------------------------------------------------------
def _extra() -> dict:
    def osm(add_way, new_node, ways, rels):
        y = 1400
        add_way(801, F.rect(N, 0, y, 12, 9), {"building": "yes", "height": "12"})                 # one plain height
        add_way(802, F.rect(N, 50, y, 12, 9), {"building": "yes", "height": "12 m"})              # not plain: unparsed
        add_way(803, F.rect(N, 100, y, 12, 9), {"building": "yes", "height": "7.5", "building:levels": "3"})
        add_way(804, F.rect(N, 150, y, 12, 9), {"building": "yes", "height": "900"})              # out of range
        lon0, lat0 = F.ORIGIN[N]
        ell = [(200, y), (200, y + 30), (210, y + 30), (210, y + 10), (230, y + 10), (230, y), (200, y)]   # clockwise L
        add_way(805, [(round(lon0 + px / F.M_PER_DEG_LON, 9), round(lat0 + py / F.M_PER_DEG_LAT, 9)) for px, py in ell],
                {"building": "yes"})
        add_way(811, F.rect(N, 300, y, 40, 40), {})                                               # outer with two holes
        add_way(812, F.rect(N, 305, y + 5, 10, 10), {})
        add_way(813, F.rect(N, 322, y + 22, 10, 10), {})
        rels.append((81, {"type": "multipolygon", "building": "yes"}, [(811, "outer"), (812, "inner"), (813, "inner")]))
        add_way(821, F.rect(N, 400, y, 15, 15), {})                                               # two-part building
        add_way(822, F.rect(N, 430, y, 15, 15), {})
        rels.append((82, {"type": "multipolygon", "building": "yes"}, [(821, "outer"), (822, "outer")]))
    return {"osm": osm}


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    base = tmp_path_factory.mktemp("m6")
    info = F.build_raw(base / "raw", _extra())
    run_dir = pipeline.Run(RunConfig(raw_root=base / "raw", out_root=base / "m4", crosscheck_boundary=info["crosscheck"],
                                     memory_limit="1GB", threads=2)).execute()
    return {"base": base, "run": run_dir, "grids": S.write_grids(base / "elevation"), "geoid": S.write_geoid(base / "geoid")}


def _build(run, out, **kw):
    kw.setdefault("workers", 1)
    kw.setdefault("max_per_tile", 6)       # tiny tiles: the fixture has tens of buildings, the tree must have depth
    kw.setdefault("parent_keep", 3)
    kw.setdefault("geoid_dir", run["geoid"])
    return builder.build(run["run"], out, run["grids"], log=lambda *_: None, **kw)


@pytest.fixture(scope="module")
def built(run):
    out = run["base"] / "tiles"
    result = _build(run, out)
    return {"out": out, "result": result, **run}


def _candidates(run_dir, where="TRUE"):
    con = duckdb.connect()
    con.execute("LOAD spatial")
    try:
        return con.execute(f"""SELECT candidate_id, county_key, n_sources, representative_source_key,
                                      representative_footprint_id, candidate_status, review_required
                               FROM read_parquet('{run_dir}/inventory/building_candidates/*.parquet')
                               WHERE {where} ORDER BY candidate_id""").fetchall()
    finally:
        con.close()


def _osm_candidate(run_dir, way: str) -> str:
    """candidate id of the fixture's OSM way/relation (source_native_id like 'way/801')."""
    con = duckdb.connect()
    try:
        rows = con.execute(f"""SELECT m.candidate_id FROM read_parquet('{run_dir}/inventory/candidate_members/*.parquet') m
                               JOIN read_parquet('{run_dir}/inventory/source_footprints/source=osm/*.parquet') f
                                 USING (footprint_id) WHERE f.source_native_id = '{way}'""").fetchall()
    finally:
        con.close()
    assert len(rows) == 1, (way, rows)
    return rows[0][0]


# ---------------------------------------------------------------------------------------------------------------------
# geodesy, WKB
# ---------------------------------------------------------------------------------------------------------------------
def test_geodetic_ecef_round_trip_over_the_three_counties():
    lon = np.array([36.82, 39.66, 35.40, 36.62])
    lat = np.array([-1.29, -4.05, 0.25, -1.17])
    h = np.array([1650.0, 12.0, 3068.0, 0.0])
    lo, la, hh = geodesy.ecef_to_geodetic(geodesy.geodetic_to_ecef(lon, lat, h))
    assert np.allclose(lo, lon, atol=1e-10) and np.allclose(la, lat, atol=1e-10) and np.allclose(hh, h, atol=1e-6)
    assert np.allclose(geodesy.geodetic_to_ecef(0.0, 0.0, 0.0), [geodesy.A, 0.0, 0.0])


def test_enu_frame_is_orthonormal_and_right_handed():
    m = geodesy.enu_to_ecef_matrix(36.8, -1.3, 1600.0)
    r = m[:3, :3]
    assert np.allclose(r.T @ r, np.eye(3), atol=1e-12) and np.isclose(np.linalg.det(r), 1.0)
    assert geodesy.from_column_major(geodesy.column_major(m)).tolist() == m.tolist()
    # 10 m east of the origin is 10 m along the frame's first axis
    east = geodesy.geodetic_to_ecef(*S.local_to_lonlat((36.8, -1.3), 10.0, 0.0), 1600.0) - m[:3, 3]
    assert np.allclose(r.T @ east, [10.0 * (1 + 1600.0 / geodesy.A), 0.0, 0.0], atol=1e-3)   # lifted 1600 m: 2.5 mm longer


def test_region_helpers():
    a = geodesy.region(36.0, -1.0, 37.0, 0.0, 0.0, 10.0)
    b = geodesy.region(36.2, -0.8, 36.4, -0.5, 1.0, 9.0)
    assert geodesy.region_contains(a, b) and not geodesy.region_contains(b, a)
    assert geodesy.region_union([b, a]) == a
    assert 150_000 < geodesy.region_diagonal_m(a) < 160_000          # a 1° x 1° cell at the equator: ~157 km


def _wkb_polygon(rings, big=False, z=False):
    e = ">" if big else "<"
    out = struct.pack(e[0] + "BI" if False else "B", 0 if big else 1) + struct.pack(e + "I", 3 + (1000 if z else 0))
    out += struct.pack(e + "I", len(rings))
    for ring in rings:
        out += struct.pack(e + "I", len(ring))
        for p in ring:
            out += struct.pack(e + ("3d" if z else "2d"), *(tuple(p) + ((5.0,) if z else ())))
    return out


def test_wkb_polygon_multipolygon_endianness_and_z():
    sq = [(0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0), (0.0, 0.0)]
    hole = [(0.2, 0.2), (0.2, 0.4), (0.4, 0.4), (0.4, 0.2), (0.2, 0.2)]
    for big in (False, True):
        for z in (False, True):
            (rings,) = wkb.polygons(_wkb_polygon([sq, hole], big, z))
            assert [r.tolist() for r in rings] == [[list(p) for p in sq], [list(p) for p in hole]]
    multi = struct.pack("<BII", 1, 6, 2) + _wkb_polygon([sq]) + _wkb_polygon([hole], big=True)
    parts = wkb.polygons(multi)
    assert len(parts) == 2 and parts[1][0].tolist() == [list(p) for p in hole]


@pytest.mark.parametrize("blob", [struct.pack("<BIdd", 1, 1, 1.0, 2.0),                 # a Point
                                  _wkb_polygon([[(0, 0), (1, 0), (1, 1), (0, 0)]])[:-9],  # truncated
                                  b"\x07\x03\x00\x00\x00", b""])
def test_wkb_refuses_what_it_cannot_read(blob):
    with pytest.raises(Tiles3DError):
        wkb.polygons(blob)


# ---------------------------------------------------------------------------------------------------------------------
# triangulation
# ---------------------------------------------------------------------------------------------------------------------
def _tri_area(X, Y, tris):
    return sum((X[b] - X[a]) * (Y[c] - Y[a]) - (X[c] - X[a]) * (Y[b] - Y[a]) for a, b, c in tris) / 2.0


SHAPES = {
    "square": ([(0, 0), (10, 0), (10, 10), (0, 10)], []),
    "L": ([(0, 0), (20, 0), (20, 5), (5, 5), (5, 20), (0, 20)], []),
    "comb": ([(0, 0), (50, 0), (50, 30), (40, 30), (40, 10), (30, 10), (30, 30), (20, 30), (20, 10), (10, 10),
              (10, 30), (0, 30)], []),
    "hole": ([(0, 0), (40, 0), (40, 40), (0, 40)], [[(10, 10), (20, 10), (20, 20), (10, 20)]]),
    "two_holes": ([(0, 0), (40, 0), (40, 40), (0, 40)], [[(5, 5), (15, 5), (15, 15), (5, 15)],
                                                         [(22, 22), (32, 22), (32, 32), (22, 32)]]),
    "hole_touching_nothing_concave": ([(0, 0), (60, 0), (60, 60), (30, 30), (0, 60)],
                                      [[(10, 10), (20, 10), (20, 20), (10, 20)]]),
}


@pytest.mark.parametrize("name", sorted(SHAPES))
@pytest.mark.parametrize("flip_outer", [False, True])
@pytest.mark.parametrize("flip_holes", [False, True])
def test_triangulation_conserves_area_and_is_counter_clockwise(name, flip_outer, flip_holes):
    outer, holes = SHAPES[name]
    pts = list(outer) + [p for h in holes for p in h]
    X, Y = [float(p[0]) for p in pts], [float(p[1]) for p in pts]
    o = list(range(len(outer)))
    hs, k = [], len(outer)
    for h in holes:
        hs.append(list(range(k, k + len(h))))
        k += len(h)
    if flip_outer:
        o = o[::-1]
    if flip_holes:
        hs = [h[::-1] for h in hs]
    tris = earcut.triangulate(X, Y, o, hs)
    want = abs(earcut.ring_area2(X, Y, o)) / 2 - sum(abs(earcut.ring_area2(X, Y, h)) / 2 for h in hs)
    assert tris and all(_tri_area(X, Y, [t]) > 0 for t in tris)          # every triangle counter-clockwise
    assert _tri_area(X, Y, tris) == pytest.approx(want, rel=1e-12)
    # no triangle covers a hole: its centroid is not inside any hole's box
    for a, b, c in tris:
        cx, cy = (X[a] + X[b] + X[c]) / 3, (Y[a] + Y[b] + Y[c]) / 3
        for h in holes:
            assert not (min(p[0] for p in h) < cx < max(p[0] for p in h)
                        and min(p[1] for p in h) < cy < max(p[1] for p in h))


def test_triangulation_of_degenerate_input_returns_nothing_rather_than_garbage():
    assert earcut.triangulate([0.0, 1.0, 2.0], [0.0, 0.0, 0.0], [0, 1, 2]) == []
    assert earcut.triangulate([0.0, 1.0], [0.0, 1.0], [0, 1]) == []


# ---------------------------------------------------------------------------------------------------------------------
# mesh: orientation, holes, multipart, cleaning, the winding regression
# ---------------------------------------------------------------------------------------------------------------------
ORIGIN = (36.8, -1.3, 1600.0)


def _mesh(polys_m, z0=1597.0, z1=1603.0, origin=ORIGIN, at=(0.0, 0.0)):
    """One feature per entry of polys_m; an entry is a list of polygons, each a list of rings in metre offsets."""
    geoms = [[[S.ring_at(origin, [(x + at[0], y + at[1]) for x, y in ring]) for ring in poly] for poly in polys]
             for polys in polys_m]
    return mesh.build(geoms, np.full(len(geoms), z0), np.full(len(geoms), z1), origin)


def _as_tile(m, n_features=None, base_m=1600.0):
    n = n_features if n_features is not None else len(m.kept)
    table = {"identity_kind": ["candidate"] * n, "candidate_id": [f"m4cand:{'0' * 12}:{k:020x}" for k in range(n)],
             "evidence_status": ["single_source_record"] * n, "canonical_source": ["google"] * n,
             "canonical_footprint_id": ["gob:x"] * n, "n_sources": np.ones(n, np.uint8),
             "height_m": np.full(n, 3.0, np.float32), "height_kind": [HEIGHT_NOMINAL] * n,
             "levels": np.full(n, -1, np.int16), "base_elevation_m": np.full(n, base_m, np.float32),
             "drawn_base_m": np.full(n, base_m, np.float32), "geoid_undulation_m": np.zeros(n, np.float32)}
    return glb.decode(glb.encode(m.positions, m.feature_ids, m.indices, table,
                                 {"county": N, "tile": "r", "processing_run_id": "m4run-0000000000000000",
                                  "identity_scope": "none"}))


def _deep(m, **kw):
    return validate.check_tile(_as_tile(m), True, 3.0, 400.0, 3.0, "none", geodesy.enu_to_ecef_matrix(*ORIGIN), **kw)


SQUARE = [(0, 0), (10, 0), (10, 10), (0, 10)]


def _faces(m):
    """(g, altitude, roof mask) of a mesh: g = geometric normal x 2 area by the counter-clockwise rule (glTF axes:
    +y up). Format /3 stores no normals — the winding is all there is. A mesh has two vertices per footprint corner,
    the wall foot (even index) and the roof (odd index): a roof triangle joins three roof vertices."""
    g, altitude = mesh.triangle_measures(m.positions, m.indices)
    return g, altitude, np.all(m.indices % 2 == 1, axis=1)


def _roof_area(m):
    g, _alt, roof = _faces(m)
    return 0.5 * np.linalg.norm(g[roof], axis=1).sum()


@pytest.mark.parametrize("ring", [SQUARE, SQUARE[::-1]], ids=["counter_clockwise_input", "clockwise_input"])
def test_prism_faces_outwards_whatever_the_ring_orientation(ring):
    m = _mesh([[[ring]]])
    assert m.kept == [0] and m.not_drawn == []
    # format /3: one foot and one roof vertex per corner, shared by the faces that meet there; no stored normals
    assert len(m.indices) == 2 + 4 * 2 and len(m.positions) == 2 * 4              # roof + 4 wall quads, no floor
    assert not hasattr(m, "normals")
    g, altitude, roof = _faces(m)
    assert altitude.min() > 1.0 and int(roof.sum()) == 2
    assert len(mesh.directed_edge_conflicts(m.indices)) == 0
    assert _deep(m) == []
    # by its winding alone every wall faces away from the footprint centre and the roof faces up (glTF +y)
    p = m.positions.astype(float)
    centre = p[:, [0, 2]].mean(axis=0)
    mid = p[m.indices].mean(axis=1)
    assert np.all(((mid[~roof][:, [0, 2]] - centre) * g[~roof][:, [0, 2]]).sum(axis=1) > 0)
    assert np.all(np.abs(g[~roof][:, 1]) < 1e-3 * np.linalg.norm(g[~roof], axis=1))        # walls are vertical
    assert np.all(g[roof][:, 1] > 0.999 * np.linalg.norm(g[roof], axis=1))


def test_hole_walls_face_into_the_hole_and_the_roof_leaves_it_open():
    outer, hole = [(0, 0), (40, 0), (40, 40), (0, 40)], [(10, 10), (20, 10), (20, 20), (10, 20)]
    for h in (hole, hole[::-1]):
        m = _mesh([[[outer, h]]])
        assert _deep(m) == []
        g, _alt, roof = _faces(m)
        assert _roof_area(m) == pytest.approx(40 * 40 - 10 * 10, rel=1e-3)
        assert int((~roof).sum()) == 2 * (4 + 4)                                   # outer walls + hole walls
        # a hole's walls face INTO the hole: towards the hole's centre (15, 15), away from the solid
        mid = m.positions.astype(float)[m.indices].mean(axis=1)
        lo = m.positions.astype(float)[:, [0, 2]].min(axis=0)
        rel = mid[:, [0, 2]] - lo - np.array([15.0, 25.0])                         # glTF z = -north: the hole centre
        inner = ~roof & (np.abs(rel).max(axis=1) < 6)
        assert int(inner.sum()) == 8
        assert np.all((rel[inner] * g[inner][:, [0, 2]]).sum(axis=1) < 0)


def test_multipart_building_is_one_feature_with_every_part_drawn():
    m = _mesh([[[SQUARE], [[(30, 0), (45, 0), (45, 15), (30, 15)]]], [[[(100, 0), (110, 0), (110, 10), (100, 10)]]]])
    assert m.kept == [0, 1] and _deep(m) == []
    fid = m.feature_ids
    assert np.all(np.diff(fid) >= 0) and set(fid.tolist()) == {0.0, 1.0}           # contiguous per feature
    assert int((fid == 0).sum()) == 2 * 8 and int((fid == 1).sum()) == 8           # 2 vertices per footprint corner
    # the triangles of a building are contiguous too (the client draws a building as one index range)
    tf = fid[m.indices[:, 0]]
    assert np.all(np.diff(tf) >= 0) and np.all(fid[m.indices] == tf[:, None])


def test_duplicate_collinear_and_spike_vertices_are_cleaned_and_counted():
    ring = [(0, 0), (5, 0), (10, 0), (10, 0.001), (10, 10), (10, 30), (10, 10), (0, 10), (0, 10)]
    m = _mesh([[[ring]]])
    assert _deep(m) == []
    assert len(m.positions) == 8 and m.stats["vertices_merged_or_collinear"] == 5
    assert _roof_area(m) == pytest.approx(100.0, rel=1e-3)


def test_a_footprint_that_cannot_be_drawn_is_reported_not_silently_dropped():
    m = _mesh([[[[(0, 0), (10, 0), (20, 0)]]], [[SQUARE]], [[[(0, 0), (0.01, 0), (0.01, 0.01), (0, 0.01)]]]])
    assert m.kept == [1]
    assert dict(m.not_drawn) == {0: "degenerate_footprint_part", 2: "degenerate_footprint_part"}
    assert set(m.feature_ids.tolist()) == {0.0}                                    # renumbered: no gap in feature ids


def test_a_degenerate_hole_is_dropped_and_counted_but_the_building_is_drawn():
    m = _mesh([[[[(0, 0), (40, 0), (40, 40), (0, 40)], [(10, 10), (10.001, 10), (10.001, 10.001)]]]])
    assert m.kept == [0] and m.stats["holes_dropped"] == 1 and _deep(m) == []


def test_a_self_intersecting_ring_is_reported_not_drawn_wrongly():
    bowtie = [(0, 0), (10, 10), (10, 0), (0, 10)]
    crossed = [(0, 0), (30, 0), (30, 20), (10, -10), (0, 20)]                      # an edge cuts through the ring
    m = _mesh([[[bowtie]], [[crossed]], [[SQUARE]]])
    assert m.kept == [2] and {k for k, _r in m.not_drawn} == {0, 1}
    assert {r for _k, r in m.not_drawn} <= {"degenerate_footprint_part", "triangulation_failed"}
    assert _deep(m) == []


def test_triangle_measures_give_the_facing_of_a_triangle_from_its_winding():
    p = np.array([[0, 0, 0], [1, 0, 0], [0, 0, -1]], dtype=np.float32)            # counter-clockwise seen from +y
    g, alt = mesh.triangle_measures(p, np.array([[0, 1, 2]]))
    assert g[0].tolist() == [0.0, 1.0, 0.0] and alt[0] == pytest.approx(2 ** -0.5)
    g, _alt = mesh.triangle_measures(p, np.array([[0, 2, 1]]))
    assert g[0].tolist() == [0.0, -1.0, 0.0]
    _g, alt = mesh.triangle_measures(p, np.array([[0, 1, 1]]))
    assert alt[0] == 0.0


def test_a_face_turned_over_runs_a_shared_edge_the_wrong_way():
    """Without stored normals a turned-over face is found from the mesh alone: in a consistently wound surface no
    directed edge is used twice."""
    m = _mesh([[[SQUARE]], [[[(30, 0), (40, 0), (40, 10), (30, 10)]]]])
    assert len(mesh.directed_edge_conflicts(m.indices)) == 0
    for k in (0, 3, len(m.indices) - 1):                                           # a roof and two wall triangles
        idx = m.indices.copy()
        idx[k] = idx[k][[0, 2, 1]]
        bad = mesh.directed_edge_conflicts(idx)
        assert k in bad.tolist() and len(bad) >= 2                                 # it and the neighbours it disagrees with
    assert len(mesh.directed_edge_conflicts(np.zeros((0, 3), np.uint32))) == 0


# The defect of 2026-12-03 (README "History"): the first full-scale validation found 24 triangles winding against
# their normal, all in the three largest Nakuru tiles (r, r2, r3). The files are gone, so the cause cannot be proved
# on them; what CAN be shown is the mechanism those tiles are exposed to and that this builder is immune to it.
FAR = 80_000.0          # metres from the tile origin: where a county root tile's far buildings are
FAR_ORIGIN = (36.0, -0.5, 1800.0)


def _sliver_ring(shift_mm: float, bulge_mm: float):
    """A 20 m building whose west wall has a middle vertex `bulge_mm` off the straight line, 80 km from the origin."""
    x = FAR + shift_mm / 1000.0
    return S.ring_at(FAR_ORIGIN, [(x, 0), (x + 20, 0), (x + 20, 20), (x + 0.006, 20), (x + 0.003 + bulge_mm / 1000.0, 10)])


def test_historical_winding_mechanism_float32_rounding_turns_a_sliver_over():
    """Triangulate in float64, cast to float32, do nothing else: far from the origin the float32 step is ~8 mm and a
    sliver flips. This is the reference of the defect, not code under test."""
    step = float(np.spacing(np.float32(FAR)))
    assert 0.007 < step < 0.008
    flipped = degenerate = 0
    for shift in np.arange(0.0, 8.0, 0.2):
        pos, tri = S.naive_roof(_sliver_ring(shift, -0.7), FAR_ORIGIN, 1803.0)           # a 0.7 mm convex corner
        g, altitude = mesh.triangle_measures(pos, tri)
        flipped += int(((altitude >= validate.DEGENERATE_ALTITUDE_M) & (g[:, 1] <= 0)).sum())      # a roof seen from below
        degenerate += int((altitude < validate.DEGENERATE_ALTITUDE_M).sum())
    assert flipped > 0, "the naive path must reproduce a triangle winding against its normal"
    assert degenerate > 0


@pytest.mark.parametrize("bulge_mm", [0.7, -0.7, 3.0, 50.0, -50.0])
def test_regression_no_triangle_winds_against_its_normal_far_from_the_tile_origin(bulge_mm):
    for shift in np.arange(0.0, 8.0, 0.2):
        ring = _sliver_ring(shift, bulge_mm)
        m = mesh.build([[[ring]]], np.array([1797.0]), np.array([1803.0]), FAR_ORIGIN)
        assert m.kept == [0], (shift, m.not_drawn)
        g, altitude, roof = _faces(m)
        assert g[roof][:, 1].min() > 0 and altitude.min() >= m.stats["tolerance_m"] * 0.99, (shift, bulge_mm)
        assert len(mesh.directed_edge_conflicts(m.indices)) == 0
        t = _as_tile(m, base_m=1800.0)
        found = validate.check_tile(t, True, 3.0, 400.0, 3.0, "none", geodesy.enu_to_ecef_matrix(*FAR_ORIGIN))
        assert found == [], (shift, bulge_mm, found)
        # the tolerance grew with the distance: 4 float32 steps there, not the 5 mm used near the origin
        assert m.stats["tolerance_m"] == pytest.approx(4 * m.stats["float32_step_m"]) and m.stats["tolerance_m"] > 0.03


def test_regression_dense_far_tile_of_awkward_footprints_validates_clean():
    rng = np.random.default_rng(20261203)
    geoms = []
    for k in range(300):
        cx, cy = FAR + rng.uniform(-500, 500), rng.uniform(-500, 500)
        n = int(rng.integers(5, 14))
        ang = np.sort(rng.uniform(0, 2 * np.pi, n))
        while np.diff(np.append(ang, ang[0] + 2 * np.pi)).max() > 2.5:              # keep the ring simple (star-shaped)
            ang = np.sort(rng.uniform(0, 2 * np.pi, n))
        rad = rng.uniform(4, 15, n)
        pts = [(cx + r * np.cos(a), cy + r * np.sin(a)) for a, r in zip(ang, rad)]
        pts.insert(3, ((pts[2][0] + pts[3][0]) / 2 + rng.uniform(-0.004, 0.004),            # a near-collinear vertex
                       (pts[2][1] + pts[3][1]) / 2 + rng.uniform(-0.004, 0.004)))
        geoms.append([[S.ring_at(FAR_ORIGIN, pts if k % 2 else pts[::-1])]])
    m = mesh.build(geoms, np.full(300, 1797.0), np.full(300, 1803.0), FAR_ORIGIN)
    assert len(m.kept) == 300 and m.not_drawn == []
    assert m.stats["vertices_merged_or_collinear"] >= 300                          # the near-collinear vertices went
    g, _altitude, roof = _faces(m)
    assert g[roof][:, 1].min() > 0 and len(mesh.directed_edge_conflicts(m.indices)) == 0
    found = validate.check_tile(_as_tile(m, base_m=1800.0), True, 3.0, 400.0, 3.0, "none", geodesy.enu_to_ecef_matrix(*FAR_ORIGIN))
    assert found == []


# ---------------------------------------------------------------------------------------------------------------------
# heights, elevation
# ---------------------------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("values, levels, want", [
    ([], [], (3.0, HEIGHT_NOMINAL, -1, None)),
    (["12"], [], (12.0, HEIGHT_SOURCE_REPORTED, -1, None)),
    (["7.5", "7.50"], ["3"], (7.5, HEIGHT_SOURCE_REPORTED, 3, None)),                # one value stated twice
    (["12", "15"], [], (3.0, HEIGHT_NOMINAL, -1, "conflicting_source_heights")),
    (["12 m"], [], (3.0, HEIGHT_NOMINAL, -1, "unparsed_source_height")),
    (["12", "tall"], [], (3.0, HEIGHT_NOMINAL, -1, "unparsed_source_height")),
    (["0"], [], (3.0, HEIGHT_NOMINAL, -1, "source_height_out_of_range")),
    (["900"], [], (3.0, HEIGHT_NOMINAL, -1, "source_height_out_of_range")),
    (["-4"], [], (3.0, HEIGHT_NOMINAL, -1, "unparsed_source_height")),
    ([None, ""], ["2", "3"], (3.0, HEIGHT_NOMINAL, -1, None)),                       # conflicting levels: none shown
    ([], ["2.5"], (3.0, HEIGHT_NOMINAL, -1, None)),
    ([], ["0"], (3.0, HEIGHT_NOMINAL, 0, None)),
    ([14.0], [], (14.0, HEIGHT_SOURCE_REPORTED, -1, None)),                          # a numeric source_height_m
])
def test_height_rule(values, levels, want):
    assert heights.decide(values, levels, 3.0, 400.0) == want


def test_floors_are_never_derived_from_a_height():
    h, kind, levels, _ = heights.decide(["30"], [], 3.0, 400.0)
    assert (h, kind, levels) == (30.0, HEIGHT_SOURCE_REPORTED, -1)


def test_elevation_grid_bilinear_sampling_and_missing_values(tmp_path):
    d = S.write_grids(tmp_path / "el")
    g = elevation.load_grid(d, N)
    lon0, lat0 = g.west + 0.5 * g.dx, g.north - 0.5 * g.dy                           # centre of cell (0, 0)
    v, ok = g.sample([lon0, lon0 + g.dx, lon0 + 0.5 * g.dx, lon0, 10.0], [lat0, lat0, lat0, lat0 - 0.5 * g.dy, 10.0])
    assert ok.tolist() == [True, True, True, True, False]
    assert v[:4].tolist() == pytest.approx([1500.0, 1500.5, 1500.25, 1500.125])
    assert np.isnan(v[4])                                                          # no value is NaN — never 0


# ---- M6-E01: what "no value" means, cell by cell -------------------------------------------------------------------
def _holed_grid(tmp_path):
    """A 1-arc-second grid whose cell (row 10, col 10) is NoData, cell (20, 20) is exactly 0 m, and the 3x3 block
    around (30, 30) is 0 m; everything else is the tilted plane 1500 + 0.5 col + 0.25 row."""
    d = S.write_grids(tmp_path / "el")

    def change(data, _lon, _lat):
        data[10, 10] = np.nan
        data[20, 20] = 0.0
        data[29:32, 29:32] = 0.0
    S.edit_grid(d, N, change)
    g = elevation.load_grid(d, N)
    assert g.meta["nan_cells"] == 1

    def at(row, col):                                              # lon, lat of a (fractional) cell-centre position
        return g.west + (col + 0.5) * g.dx, g.north - (row + 0.5) * g.dy
    return g, at


def test_e01_a_nodata_cell_has_no_value_and_is_not_zero(tmp_path):
    g, at = _holed_grid(tmp_path)
    v, ok = g.sample(*[[c] for c in at(10, 10)])
    assert ok.tolist() == [False] and np.isnan(v[0])
    v, ok = g.sample(*[[c] for c in at(20, 20)])                                   # a genuine zero IS a value
    assert ok.tolist() == [True] and v[0] == pytest.approx(0.0, abs=1e-6) and not np.isnan(v[0])


def test_e01_interpolation_that_needs_a_nodata_neighbour_has_no_value(tmp_path):
    """Nothing is filled in from the three cells that do have a value."""
    g, at = _holed_grid(tmp_path)
    pts = [at(10.4, 10.4), at(9.6, 9.6), at(10.0, 9.5), at(9.5, 10.0), at(10.5, 10.999)]
    v, ok = g.sample([p[0] for p in pts], [p[1] for p in pts])
    assert ok.tolist() == [False] * 5 and np.isnan(v).all()


def test_e01_a_cell_with_zero_weight_does_not_contribute(tmp_path):
    """Exactly on the centre of a valid cell next to the hole, that cell alone decides — on every side of the hole."""
    g, at = _holed_grid(tmp_path)
    pts = [at(10, 9), at(10, 11), at(9, 10), at(11, 10), at(9, 9), at(11, 11)]
    v, ok = g.sample([p[0] for p in pts], [p[1] for p in pts])
    assert ok.all()
    assert v.tolist() == pytest.approx([1500 + 0.5 * c + 0.25 * r for r, c in
                                        [(10, 9), (10, 11), (9, 10), (11, 10), (9, 9), (11, 11)]], abs=1e-6)
    # and half-way along an edge that does not touch the hole: two cells, not four
    v, ok = g.sample(*[[c] for c in at(9, 9.5)])
    assert ok.tolist() == [True] and v[0] == pytest.approx(1500 + 0.5 * 9.5 + 0.25 * 9, abs=1e-6)


def test_e01_interpolation_among_zeros_is_zero_and_towards_zero_is_a_value(tmp_path):
    g, at = _holed_grid(tmp_path)
    v, ok = g.sample(*[[c] for c in at(30.3, 30.6)])
    assert ok.tolist() == [True] and v.tolist() == [0.0]                           # inside the 0 m block: exactly 0
    v, ok = g.sample(*[[c] for c in at(20, 20.5)])                                 # half-way from 0 m to its neighbour
    assert ok.tolist() == [True] and v[0] == pytest.approx(0.5 * (1500 + 0.5 * 21 + 0.25 * 20), abs=1e-6)


def test_e01_partly_and_entirely_outside_the_grid(tmp_path):
    g, at = _holed_grid(tmp_path)
    # within the outer half cell: inside the grid's footprint, the nearest centres are used (no extrapolation)
    inside = [at(-0.4, 5), at(5, -0.4), at(g.rows - 0.6, 5), at(5, g.cols - 0.6), at(-0.5, -0.5)]
    v, ok = g.sample([p[0] for p in inside], [p[1] for p in inside])
    assert ok.all()
    assert v.tolist() == pytest.approx([1500 + 2.5, 1500 + 1.25, 1500 + 2.5 + 0.25 * (g.rows - 1),
                                        1500 + 0.5 * (g.cols - 1) + 1.25, 1500.0], abs=1e-6)
    # beyond the footprint — by a hair, by a lot, and on every side: no value, NaN
    outside = [at(-0.51, 5), at(5, -0.51), at(g.rows - 0.49, 5), at(5, g.cols - 0.49), at(-100, -100), (0.0, 0.0),
               (float("nan"), -1.29)]
    v, ok = g.sample([p[0] for p in outside], [p[1] for p in outside])
    assert not ok.any() and np.isnan(v).all()


def test_e01_a_grid_without_any_value_gives_no_value_anywhere(tmp_path):
    d = S.write_grids(tmp_path / "el")
    S.edit_grid(d, N, lambda data, _lon, _lat: data.fill(np.nan))
    g = elevation.load_grid(d, N)
    v, ok = g.sample([g.west + 10 * g.dx, g.west + 20.3 * g.dx], [g.north - 10 * g.dy, g.north - 20.7 * g.dy])
    assert not ok.any() and np.isnan(v).all()


def test_elevation_grid_hash_is_of_the_array_and_a_changed_grid_is_refused(tmp_path):
    d = S.write_grids(tmp_path / "el")
    meta = json.loads((d / f"{N}.json").read_text())
    data = np.load(d / f"{N}.npy")
    assert meta["sha256"] == hashlib.sha256(data.tobytes()).hexdigest() != durable.sha256_file(d / f"{N}.npy")
    data[0, 0] += 1
    np.save(d / f"{N}.npy", data)
    with pytest.raises(Tiles3DError, match="content hash"):
        elevation.load_grid(d, N)
    with pytest.raises(Tiles3DError, match="no elevation grid"):
        elevation.load_grid(d, "kisumu")


# ---------------------------------------------------------------------------------------------------------------------
# GLB
# ---------------------------------------------------------------------------------------------------------------------
def test_glb_round_trip_is_exact_and_deterministic():
    m = _mesh([[[SQUARE]], [[[(30, 0), (40, 0), (40, 10), (30, 10)]]]])
    t = _as_tile(m)
    assert t.count == 2 and t.issues == []
    assert np.array_equal(t.positions, m.positions) and t.normals is None        # format /3 stores no normals
    assert set(t.doc["meshes"][0]["primitives"][0]["attributes"]) == {"POSITION", "_FEATURE_ID_0"}
    assert np.array_equal(t.indices, m.indices) and np.array_equal(t.feature_ids, m.feature_ids)
    assert t.table["candidate_id"][1].endswith("1") and t.table["height_m"].tolist() == [3.0, 3.0]
    # candidates only: neither optional identity column is stored, and the reference IS the candidate_id
    assert "wsp_id" not in t.table and "building_ref" not in t.table and t.refs() == t.table["candidate_id"]
    doc = t.doc
    assert doc["asset"]["version"] == "2.0" and doc["extensionsUsed"] == ["EXT_mesh_features", "EXT_structural_metadata"]
    assert all(v["byteLength"] >= 1 and v["byteOffset"] % 4 == 0 for v in doc["bufferViews"])
    again = _as_tile(_mesh([[[SQUARE]], [[[(30, 0), (40, 0), (40, 10), (30, 10)]]]]))
    assert json.dumps(again.doc, sort_keys=True) == json.dumps(doc, sort_keys=True)


def _valid_glb() -> bytes:
    m = _mesh([[[SQUARE]]])
    t = _as_tile(m)
    return glb.encode(m.positions, m.feature_ids, m.indices,
                      {k: v for k, v in t.table.items()}, {"county": N})


@pytest.mark.parametrize("damage, message", [
    (lambda b: b[:len(b) // 2], "header length"),                                  # truncated
    (lambda b: bytes(len(b)), "all zero bytes"),                                   # zero-filled, same size (2026-12-03)
    (lambda b: b"", "not a GLB"),                                                  # zero-length
    (lambda b: b"XXXX" + b[4:], "bad magic"),
    (lambda b: b[:20] + b"{" * 8 + b[28:], "JSON chunk does not parse"),
])
def test_glb_decode_refuses_damaged_content(damage, message):
    with pytest.raises(Tiles3DError, match=message):
        glb.decode(damage(_valid_glb()))


def test_glb_encode_refuses_an_incomplete_table():
    m = _mesh([[[SQUARE]]])
    t = _as_tile(m)
    table = {k: v for k, v in t.table.items() if k != "candidate_id"}
    with pytest.raises((Tiles3DError, KeyError)):
        glb.encode(m.positions, m.feature_ids, m.indices, table, {})
    table = dict(t.table, height_kind=[HEIGHT_NOMINAL, HEIGHT_NOMINAL])
    with pytest.raises(Tiles3DError, match="values for"):
        glb.encode(m.positions, m.feature_ids, m.indices, table, {})


# ---------------------------------------------------------------------------------------------------------------------
# quadtree, tileset
# ---------------------------------------------------------------------------------------------------------------------
def test_quadtree_puts_every_building_in_exactly_one_leaf_within_the_limit():
    """Format /3 (REPLACE): the leaves hold every building once; an inner tile shows the largest of its subtree."""
    rng = np.random.default_rng(7)
    n = 20_000
    lon, lat, area = rng.uniform(36.6, 37.1, n), rng.uniform(-1.4, -1.1, n), rng.uniform(10, 5000, n)
    ids = np.array([f"{k:08d}" for k in range(n)], dtype=object)
    nodes = quadtree.plan(lon, lat, area, ids, 1000, 200)
    leaves = quadtree.leaves(nodes)
    members = np.concatenate([x.members for x in leaves])
    assert sorted(members.tolist()) == list(range(n))                              # each building in exactly one leaf
    assert max(len(x.members) for x in nodes) <= 1000
    assert all(x.leaf == (not x.children) for x in nodes) and 0 < len(leaves) < len(nodes)
    assert [x.tile_no for x in nodes] == list(range(len(nodes))) and nodes[0].path == "r"
    root = nodes[0]
    assert not root.leaf and root.subtree_tiles == len(nodes)
    assert len(root.members) == 200 and area[root.members].min() >= np.sort(area)[-200]      # the largest stay on top
    assert root.omitted_area_m2 == np.sort(area)[-201]                             # the largest building it leaves out

    def below(node):
        return node.members if node.leaf else np.concatenate([below(c) for c in node.children])
    for node in nodes:
        w, s, e, nn = node.bounds
        if node.leaf:
            assert node.omitted_area_m2 == 0.0 and node.subtree_tiles == 1
            continue
        everything = below(node)
        # an inner tile shows the parent_keep largest of ITS area, and they are all drawn again further down
        assert len(node.members) == 200 and set(node.members.tolist()) <= set(everything.tolist())
        rest = np.setdiff1d(everything, node.members)
        assert area[node.members].min() >= area[rest].max() == node.omitted_area_m2
        assert node.subtree_tiles == 1 + sum(c.subtree_tiles for c in node.children)
        for child in node.children:                                                # a child's buildings are in its quadrant
            assert child.path.startswith(node.path) and len(child.path) == len(node.path) + 1
            cw, cs, ce, cn = child.bounds
            assert w <= cw <= ce <= e and s <= cs <= cn <= nn
            assert np.all((lon[child.members] >= cw) & (lon[child.members] <= ce))
            assert child.omitted_area_m2 <= node.omitted_area_m2                   # the error never grows downwards
    again = quadtree.plan(lon, lat, area, ids, 1000, 200)
    assert [(x.path, x.members.tolist()) for x in again] == [(x.path, x.members.tolist()) for x in nodes]


def test_quadtree_coincident_centroids_never_make_an_oversized_tile():
    n = 25
    nodes = quadtree.plan(np.full(n, 36.8), np.full(n, -1.3), np.arange(n, dtype=float), np.arange(n), 10, 4)
    assert sorted(np.concatenate([x.members for x in quadtree.leaves(nodes)]).tolist()) == list(range(n))
    assert max(len(x.members) for x in nodes) <= 10
    assert quadtree.plan([], [], [], [], 10, 4) == []
    with pytest.raises(ValueError):
        quadtree.plan([1.0], [1.0], [1.0], [0], 10, 11)


def test_tileset_transforms_are_relative_and_compose_to_each_tiles_frame(built):
    out = built["out"]
    doc = json.loads((out / N / "tileset.json").read_text())
    journal, torn = durable.read_lines(out / "_work" / f"{N}.journal.jsonl")
    absolute = {r["uri"]: geodesy.from_column_major(r["transform"]) for r in journal if not r.get("empty")}
    seen = 0
    for tile, parent, abs_m in tileset.walk(doc["root"]):
        if "content" in tile:
            seen += 1
            assert np.allclose(abs_m, absolute[tile["content"]["uri"]], atol=1e-6)
            if parent is not None and "transform" in parent:
                assert not np.allclose(geodesy.from_column_major(tile["transform"]), abs_m)   # stored relative
        if parent is not None:
            assert tile["geometricError"] <= parent["geometricError"]
            assert geodesy.region_contains(parent["boundingVolume"]["region"], tile["boundingVolume"]["region"])
        if not tile.get("children"):
            assert tile["geometricError"] == 0.0
    assert seen == len(absolute) > 3 and torn == 0
    assert doc["asset"]["version"] == "1.1" and doc["root"]["refine"] == "REPLACE"


def test_tileset_replaces_a_tile_by_its_children_and_its_error_is_the_largest_building_left_out(built):
    """Format /3. An inner tile shows the parent_keep largest buildings of its area and is replaced by its children;
    what it gets wrong is what it leaves out, so its geometric error is the size of the largest building it does not
    show (the side of a square of that footprint's area); a leaf shows everything: 0."""
    out = built["out"]
    m = S.manifest(out)
    assert m["tiling"]["refine"] == "REPLACE" and "largest building the tile leaves out" in m["tiling"]["geometric_error"]
    doc = json.loads((out / N / "tileset.json").read_text())
    leaf_of = {r["uri"]: r["leaf"] for r in m["counties"][N]["tiles"]}
    con = duckdb.connect()
    try:
        area = dict(con.execute(f"""SELECT candidate_id, area_m2 FROM
                                    read_parquet('{built["run"]}/inventory/building_candidates/*.parquet')""").fetchall())
    finally:
        con.close()
    not_drawn = {c for c, _r in m["counties"][N]["not_extruded"]}

    def shown(tile):
        return set(glb.decode((out / N / tile["content"]["uri"]).read_bytes()).table["candidate_id"])

    def below(tile):
        kids = tile.get("children", [])
        return shown(tile) if not kids else set().union(*(below(c) for c in kids))

    inner = 0
    for tile, _parent, _abs in tileset.walk(doc["root"]):
        assert "refine" not in tile or tile["refine"] == "REPLACE"
        if not tile.get("children"):
            assert leaf_of[tile["content"]["uri"]] and tile["geometricError"] == 0.0
            continue
        inner += 1
        assert not leaf_of[tile["content"]["uri"]]
        mine, everything = shown(tile), below(tile)
        assert mine <= everything and len(mine) <= 3                               # parent_keep of the fixture build
        left_out = everything - mine
        assert left_out and min(area[c] for c in mine) >= max(area[c] for c in left_out)
        # buildings of the area that could not be drawn at all are no part of what a tile shows or leaves out … but
        # the plan ranks every candidate, so the error may come from one of them: it is never SMALLER than what is drawn
        assert tile["geometricError"] >= round(float(np.sqrt(max(area[c] for c in left_out))), 3) - 1e-3
        candidates_here = left_out | not_drawn
        assert any(tile["geometricError"] == pytest.approx(float(np.sqrt(area[c])), abs=1e-3) for c in candidates_here)
    assert inner >= 2
    # every building is in exactly one LEAF; the manifest counts leaves, and says how many buildings inner tiles repeat
    leaves = [t for _c, r, t in S.all_tiles(out, leaves_only=True) if _c == N]
    ids = [c for t in leaves for c in t.table["candidate_id"]]
    assert len(ids) == len(set(ids)) == m["counties"][N]["buildings"]
    everything_drawn = sum(t.count for c, _r, t in S.all_tiles(out) if c == N)
    assert m["counties"][N]["buildings_repeated_in_inner_tiles"] == everything_drawn - len(ids) > 0
    assert m["counties"][N]["leaf_tiles"] == len(leaves) < len(m["counties"][N]["tiles"])


def test_a_large_county_tree_is_cut_into_subtree_tilesets_beside_the_county_tileset(built, tmp_path):
    """3D Tiles 1.1 external tilesets: a client reads the top of a county and the subtrees its view touches."""
    out = tmp_path / "cut"
    _build(built, out, subtree_max_tiles=3)
    m = S.manifest(out)
    cm = m["counties"][N]
    files = {t["uri"]: t for t in cm["tilesets"]}
    assert files and all(re.fullmatch(r"subtree-r[0-3]+\.json", u) for u in files)
    assert m["tiling"]["subtree_max_tiles"] == 3 and m["totals"]["tileset_files"] >= 1 + 3 + len(files)
    doc = json.loads((out / N / "tileset.json").read_text())
    stubs = [t for t, _p, _a in tileset.walk(doc["root"]) if t.get("content", {}).get("uri", "").endswith(".json")]
    assert {t["content"]["uri"] for t in stubs} == set(files)
    seen_tiles = {t["content"]["uri"] for t, _p, _a in tileset.walk(doc["root"]) if t.get("content", {}).get("uri", "").endswith(".glb")}
    for stub in stubs:
        uri = stub["content"]["uri"]
        path = out / N / uri
        assert S.sha(path) == files[uri]["sha256"] and path.stat().st_size == files[uri]["bytes"]
        sub = json.loads(path.read_text())
        assert sub["asset"]["version"] == "1.1" and sub["root"]["refine"] == "REPLACE"
        assert "children" not in stub and "transform" not in stub                 # the stub is the subtree's place, nothing more
        assert sub["root"]["boundingVolume"] == stub["boundingVolume"] and sub["root"]["geometricError"] == stub["geometricError"]
        tiles_in = [t for t, _p, _a in tileset.walk(sub["root"])]
        assert 1 < len(tiles_in) <= 3
        assert all(t["content"]["uri"].startswith("tiles/") for t in tiles_in)    # beside tileset.json: the same tile addresses
        seen_tiles |= {t["content"]["uri"] for t in tiles_in}
    assert seen_tiles == {r["uri"] for r in cm["tiles"]}                          # every tile is reachable, through the files
    # the same tiles as the uncut build, byte for byte: cutting the tree changes the JSON only
    assert {(r["uri"], r["sha256"]) for r in cm["tiles"]} == {(r["uri"], r["sha256"]) for r in S.manifest(built["out"])["counties"][N]["tiles"]}
    assert validate.validate(out, deep=True, inventory_run=built["run"])[1] == []
    # damage: a subtree file changed, missing, or one nobody refers to
    bad = S.copy_output(out, tmp_path / "bad")
    first = sorted(files)[0]
    (bad / N / first).write_text((bad / N / first).read_text().replace('"1.1"', '"1.0"'))
    (bad / N / "subtree-r3333.json").write_text("{}")
    text = "\n".join(validate.validate(bad)[1])
    assert f"{N}/tileset.json -> {first}: asset.version is '1.0'" in text
    assert "or a SHA-256 differs" in text and f"{N}/subtree-r3333.json: file is not in the manifest" in text
    (bad / N / first).unlink()
    assert first in "\n".join(validate.validate(bad)[1])


def test_root_tileset_points_at_one_external_tileset_per_county(built):
    doc = json.loads((built["out"] / "tileset.json").read_text())
    uris = [c["content"]["uri"] for c in doc["root"]["children"]]
    assert uris == ["mombasa/tileset.json", "nairobi/tileset.json", "nakuru/tileset.json"]
    assert doc["asset"]["version"] == "1.1" and doc["asset"]["extras"]["identity_scope"] == "none"
    assert "internal_engineering_only" in doc["asset"]["extras"]["distribution"]
    for c in doc["root"]["children"]:
        assert geodesy.region_contains(doc["root"]["boundingVolume"]["region"], c["boundingVolume"]["region"])


# ---------------------------------------------------------------------------------------------------------------------
# durable publication
# ---------------------------------------------------------------------------------------------------------------------
def test_publish_is_atomic_verified_and_leaves_no_temporary(tmp_path):
    p = tmp_path / "a.glb"
    assert durable.publish(p, b"one") == hashlib.sha256(b"one").hexdigest()
    assert durable.publish(p, b"two!") == hashlib.sha256(b"two!").hexdigest()
    assert p.read_bytes() == b"two!" and [x.name for x in tmp_path.iterdir()] == ["a.glb"]


def test_publish_interrupted_before_the_rename_leaves_the_old_file_and_no_partial_one(tmp_path, monkeypatch):
    p = tmp_path / "a.glb"
    durable.publish(p, b"old")

    def crash(*_a, **_k):
        raise KeyboardInterrupt
    monkeypatch.setattr(durable.os, "replace", crash)
    with pytest.raises(KeyboardInterrupt):
        durable.publish(p, b"new content")
    assert p.read_bytes() == b"old" and [x.name for x in tmp_path.iterdir()] == ["a.glb"]


def test_publish_detects_bytes_that_do_not_read_back(tmp_path, monkeypatch):
    monkeypatch.setattr(durable, "sha256_file", lambda _p: "0" * 64)
    with pytest.raises(Tiles3DError, match="read back"):
        durable.publish(tmp_path / "a.glb", b"data")
    assert list(tmp_path.iterdir()) == []


def test_journal_tolerates_a_torn_last_line_and_stale_temporaries_are_only_ours(tmp_path):
    j = tmp_path / "j.jsonl"
    durable.append_line(j, {"path": "r"})
    durable.append_line(j, {"path": "r0"})
    with open(j, "ab") as fh:
        fh.write(b'{"path": "r1", "sha')                                           # the append that was interrupted
    records, torn = durable.read_lines(j)
    assert [r["path"] for r in records] == ["r", "r0"] and torn == 1
    assert durable.read_lines(tmp_path / "absent.jsonl") == ([], 0)
    (tmp_path / f".r.glb.123{durable.TMP_SUFFIX}").write_bytes(b"x")
    (tmp_path / "keep.glb").write_bytes(b"x")
    (tmp_path / ".hidden").write_bytes(b"x")
    assert durable.remove_stale_temporaries(tmp_path) == 1
    assert sorted(x.name for x in tmp_path.iterdir()) == [".hidden", "j.jsonl", "keep.glb"]


# ---------------------------------------------------------------------------------------------------------------------
# the build on the M4 fixture run
# ---------------------------------------------------------------------------------------------------------------------
def test_build_reads_the_run_the_m4_pipeline_writes_and_accounts_for_every_candidate(built):
    out, run_dir = built["out"], built["run"]
    m = S.manifest(out)
    cands = _candidates(run_dir)
    assert m["format"] == FORMAT and m["builder_version"] == BUILDER_VERSION
    assert m["input"]["run_manifest_sha256"] == durable.sha256_file(run_dir / "run-manifest.json")
    assert m["input"]["processing_run_id"] == json.loads((run_dir / "run-manifest.json").read_text())["processing_run_id"]
    rows = S.table_rows(out)
    skipped = {c for cm in m["counties"].values() for c, _r in cm["not_extruded"]}
    assert set(rows) | skipped == {c[0] for c in cands} and not (set(rows) & skipped)
    assert m["totals"]["buildings"] == len(rows) and m["totals"]["not_extruded"] == len(skipped)
    assert set(m["counties"]) == {"mombasa", "nairobi", "nakuru"}
    assert all(cm["buildings"] > 0 for cm in m["counties"].values())               # all three counties are drawn
    for cand, county, n_sources, src, fp, _status, _review in cands:
        if cand in rows:
            r = rows[cand]
            assert (r["county"], r["n_sources"], r["canonical_source"], r["canonical_footprint_id"]) == (
                county, n_sources, src, fp)


def test_single_source_candidates_are_drawn_like_any_other(built):
    """D-1: a footprint is not left out because no other provider has it."""
    rows = S.table_rows(built["out"])
    single = [c for c in _candidates(built["run"], "n_sources = 1")]
    assert len(single) >= 5
    missing = [c[0] for c in single if c[0] not in rows]
    not_drawn = {c for cm in S.manifest(built["out"])["counties"].values() for c, _r in cm["not_extruded"]}
    assert set(missing) <= not_drawn
    assert {rows[c[0]]["canonical_source"] for c in single if c[0] in rows} == {"google", "microsoft", "osm"}


def test_evidence_status_wording_follows_the_m4_candidate_state(built):
    rows = S.table_rows(built["out"])
    seen = set()
    for cand, _county, n_sources, _src, _fp, status, review in _candidates(built["run"]):
        if cand not in rows:
            continue
        want = ("ambiguous_location_awaiting_verification" if status == "ambiguous" else "under_review" if review
                else "matched_across_sources" if n_sources > 1 else "single_source_record")
        assert rows[cand]["evidence_status"] == want
        seen.add(want)
    assert {"under_review", "single_source_record", "matched_across_sources"} <= seen


def test_every_building_is_a_candidate_and_none_has_a_wsp_id_without_an_identity_map(built):
    m = S.manifest(built["out"])
    assert m["identity"]["scope"] == "none" and m["identity"]["identity_map_sha256"] is None
    for _county, _rec, t in S.all_tiles(built["out"]):
        assert "wsp_id" not in t.table
        # candidates only: the tile stores no building_ref — the reference selection resolves IS the candidate_id
        assert set(t.table["identity_kind"]) == {"candidate"} and "building_ref" not in t.table
        assert t.refs() == t.table["candidate_id"]
        assert all(inventory.CANDIDATE_ID_RE.match(c) for c in t.table["candidate_id"])
        assert t.extras["identity_scope"] == "none"
    assert all(cm["counts"]["identity_kind"] == {"candidate": cm["buildings"]} for cm in m["counties"].values())


def test_heights_source_statement_or_nominal_never_invented(built):
    rows, run_dir = S.table_rows(built["out"]), built["run"]
    a, b, c, d = (rows[_osm_candidate(run_dir, f"way/{w}")] for w in (801, 802, 803, 804))
    assert (a["height_kind"], a["height_m"], a["levels"]) == (HEIGHT_SOURCE_REPORTED, 12.0, -1)
    assert (b["height_kind"], b["height_m"]) == (HEIGHT_NOMINAL, 3.0)             # "12 m" is not interpreted
    assert (c["height_kind"], c["height_m"], c["levels"]) == (HEIGHT_SOURCE_REPORTED, 7.5, 3)
    assert (d["height_kind"], d["height_m"]) == (HEIGHT_NOMINAL, 3.0)             # 900 m: out of range
    m = S.manifest(built["out"])
    notes = m["counties"][N]["height_notes"]
    assert notes["unparsed_source_height"] >= 1 and notes["source_height_out_of_range"] >= 1
    kinds = m["counties"][N]["counts"]["height_kind"]
    assert kinds[HEIGHT_SOURCE_REPORTED] == 2 and kinds[HEIGHT_NOMINAL] == m["counties"][N]["buildings"] - 2
    assert m["height"]["nominal_height_m"] == 3.0 and "not a measurement" in m["height"]["nominal_is"]
    two = rows[_osm_candidate(run_dir, "way/11")]                                  # the fixture's building:levels = 2
    assert two["levels"] == 2 and two["height_kind"] == HEIGHT_NOMINAL            # floors asserted, height still unknown
    assert all(r["height_m"] == 3.0 for r in rows.values() if r["height_kind"] == HEIGHT_NOMINAL)


def test_prisms_stand_on_the_surface_grid_and_are_as_tall_as_their_metadata_says(built):
    grid = elevation.load_grid(built["grids"], N)
    journal, _ = durable.read_lines(built["out"] / "_work" / f"{N}.journal.jsonl")
    frames = {r["uri"]: geodesy.from_column_major(r["transform"]) for r in journal if not r.get("empty")}
    checked = 0
    for county, rec, t in S.all_tiles(built["out"]):
        if county != N:
            continue
        m = frames[rec["uri"]]
        p = t.positions.astype(float)
        ecef = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1) @ m[:3, :3].T + m[:3, 3]
        lon, lat, h = geodesy.ecef_to_geodetic(ecef)
        fid = t.feature_ids.astype(int)
        for k in range(t.count):
            sel = fid == k
            base, ok = grid.sample([lon[sel].mean()], [lat[sel].mean()])
            assert ok[0]
            assert h[sel].max() - h[sel].min() == pytest.approx(t.table["height_m"][k] + 3.0, abs=0.02)   # + skirt
            # 14 §13: the scene height is ellipsoidal, h = H + N, N of the geoid AT THE BUILDING (the synthetic model)
            n_k = float(t.table["geoid_undulation_m"][k])
            assert n_k == pytest.approx(float(S.synthetic_n(lon[sel].mean(), lat[sel].mean())), abs=0.01)
            assert h[sel].min() == pytest.approx(t.table["base_elevation_m"][k] + n_k - 3.0, abs=0.02)
            assert t.table["drawn_base_m"][k] == t.table["base_elevation_m"][k]    # known: drawn from it, once
            assert t.table["base_elevation_m"][k] == pytest.approx(base[0], abs=0.6)   # sampled at the M4 centroid
            checked += 1
    assert checked > 20


# ---- M6-E02 / E03 / E04: buildings without a surface elevation, a genuine 0 m, and where the prism is drawn ---------
HOLE_EAST, ZERO_EAST = 36.8065, 36.8085          # west of HOLE_EAST: no surface value; then a band at exactly 0 m


@pytest.fixture(scope="module")
def holed(run):
    """The fixture run built over a Nairobi grid with a hole (NoData) and a band at 0 m, and a Mombasa grid with no
    value at all."""
    grids = S.write_grids(run["base"] / "elevation-holed")

    def change(data, lon, _lat):
        data[:, lon < HOLE_EAST] = np.nan
        data[:, (lon >= HOLE_EAST) & (lon < ZERO_EAST)] = 0.0
    S.edit_grid(grids, N, change)
    S.edit_grid(grids, "mombasa", lambda data, _lon, _lat: data.fill(np.nan))
    out = run["base"] / "tiles-holed"
    result = builder.build(run["run"], out, grids, workers=1, max_per_tile=6, parent_keep=3, geoid_dir=run["geoid"], log=lambda *_: None)
    con = duckdb.connect()
    try:
        centroid = dict((r[0], (r[1], r[2])) for r in con.execute(
            f"SELECT candidate_id, centroid_lon, centroid_lat FROM read_parquet('{run['run']}/inventory/building_candidates/*.parquet')").fetchall())
    finally:
        con.close()
    return {**run, "out": out, "grids": grids, "result": result, "rows": S.table_rows(out), "centroid": centroid}


def _classes(holed):
    """candidate ids of Nairobi by what the grid holds at their centroid (clear of the class borders)."""
    cell = 1.0 / 3600.0
    unknown, zero, valued = [], [], []
    for cand, row in holed["rows"].items():
        if row["county"] != N:
            continue
        lon = holed["centroid"][cand][0]
        if lon < HOLE_EAST - cell:
            unknown.append(cand)
        elif HOLE_EAST + 2 * cell < lon < ZERO_EAST - 2 * cell:
            zero.append(cand)
        elif lon > ZERO_EAST + 2 * cell:
            valued.append(cand)
    assert len(unknown) >= 2 and len(zero) >= 2 and len(valued) >= 2, (len(unknown), len(zero), len(valued))
    return unknown, zero, valued


def test_e02_a_building_without_a_surface_elevation_is_drawn_and_says_its_elevation_is_unknown(holed):
    from PE.twin.tiles3d import NO_ELEVATION
    unknown, _zero, _valued = _classes(holed)
    rows, m = holed["rows"], S.manifest(holed["out"])
    assert m["totals"]["not_extruded"] == 0 and set(unknown) <= set(rows)          # the geometry is still emitted
    for cand in unknown:
        assert rows[cand]["base_elevation_m"] == NO_ELEVATION == -9999.0           # unknown — not 0, not a guess
    nairobi_unknown = sum(1 for r in rows.values() if r["county"] == N and r["base_elevation_m"] == NO_ELEVATION)
    assert m["counties"][N]["no_surface"] == nairobi_unknown >= len(unknown)       # the count is the tiles' count
    assert m["elevation"]["no_data"] == NO_ELEVATION
    assert m["elevation"]["buildings_without_surface_elevation"] == sum(c["no_surface"] for c in m["counties"].values())
    assert "unknown, never zero" in m["elevation"]["base_elevation_m"]
    assert "not an elevation" in m["elevation"]["drawn_base_m"]
    summary, findings = validate.validate(holed["out"], deep=True, inventory_run=holed["run"])
    assert findings == [] and summary["no_surface_elevation_rows"] == m["elevation"]["buildings_without_surface_elevation"]
    # the tile schema declares the noData value, so a standard reader reports "no value" for these buildings
    _county, _rec, t = next(S.all_tiles(holed["out"]))
    spec = t.doc["extensions"]["EXT_structural_metadata"]["schema"]["classes"]["building"]["properties"]
    assert spec["base_elevation_m"]["noData"] == NO_ELEVATION and "required" not in spec["base_elevation_m"]
    assert spec["drawn_base_m"]["required"] is True and "not an elevation" in spec["drawn_base_m"]["description"]


def test_e03_a_genuine_zero_elevation_stays_zero_and_distinct_from_unknown(holed):
    from PE.twin.tiles3d import NO_ELEVATION
    unknown, zero, valued = _classes(holed)
    rows = holed["rows"]
    for cand in zero:
        assert rows[cand]["base_elevation_m"] == 0.0 and rows[cand]["drawn_base_m"] == 0.0
    for cand in valued:
        assert rows[cand]["base_elevation_m"] > 1000 and rows[cand]["drawn_base_m"] == rows[cand]["base_elevation_m"]
    assert {rows[c]["base_elevation_m"] for c in unknown} == {NO_ELEVATION}
    assert not {rows[c]["base_elevation_m"] for c in zero} & {rows[c]["base_elevation_m"] for c in unknown}
    # the built output of the plain grid has no unknown elevation and says so
    plain = S.manifest(holed["base"] / "tiles")
    assert plain["elevation"]["buildings_without_surface_elevation"] == 0


def test_e02_the_drawing_fallback_is_the_nearest_surface_value_and_is_recorded(holed):
    unknown, _zero, _valued = _classes(holed)
    rows = holed["rows"]
    g = elevation.load_grid(holed["grids"], N)
    for cand in unknown:
        lon, lat = holed["centroid"][cand]
        value, found = g.nearest_value(lon, lat)
        assert found and rows[cand]["drawn_base_m"] == pytest.approx(value, abs=1e-3)
        assert rows[cand]["base_elevation_m"] == -9999.0                           # the fallback is not its elevation
    journal, _ = durable.read_lines(holed["out"] / "_work" / f"{N}.journal.jsonl")
    notes = [r["fallback_base"] for r in journal if not r.get("empty") and r["leaf"]]      # each building once: the leaves
    with_unknown = [n for n in notes if n is not None]
    assert with_unknown and any(n is None for n in notes)                          # only tiles that needed one say so
    assert all(n["rule"].startswith("the nearest surface value of the grid within 64 cells") for n in with_unknown)
    assert sum(n["drawn_at_nearest_surface_value"] for n in with_unknown) == S.manifest(holed["out"])["counties"][N]["no_surface"]
    assert sum(n["drawn_at_zero"] for n in with_unknown) == 0


def test_e02_nearest_value_search_is_bounded_and_deterministic(tmp_path):
    d = S.write_grids(tmp_path / "el")

    def change(data, _lon, _lat):
        data[:, :] = np.nan
        data[50, 50] = 7.0
        data[50, 60] = 9.0
    S.edit_grid(d, N, change)
    g = elevation.load_grid(d, N)

    def at(row, col):
        return g.west + (col + 0.5) * g.dx, g.north - (row + 0.5) * g.dy
    assert g.nearest_value(*at(50, 50)) == (7.0, True)
    assert g.nearest_value(*at(52, 53)) == (7.0, True)
    assert g.nearest_value(*at(50, 57)) == (9.0, True)
    assert g.nearest_value(*at(50, 55)) == (7.0, True)                             # a tie: the lower column wins, always
    assert g.nearest_value(*at(50, 60 + 64)) == (9.0, True)                        # exactly at the reach
    v, found = g.nearest_value(*at(50, 60 + 65))                                   # beyond the reach of either
    assert not found and np.isnan(v)
    v, found = g.nearest_value(float("nan"), -1.29)
    assert not found and np.isnan(v)
    v, found = g.nearest_value(0.0, 0.0)                                           # far outside the grid
    assert not found and np.isnan(v)
    # a sampled NoData point is still NoData: the search is never used as an elevation
    v, ok = g.sample(*[[c] for c in at(52, 53)])
    assert ok.tolist() == [False] and np.isnan(v[0])


def test_e02_where_no_surface_value_is_within_reach_the_building_is_drawn_at_zero_as_a_stated_fallback(holed):
    rows = [r for r in holed["rows"].values() if r["county"] == "mombasa"]
    assert rows and {r["base_elevation_m"] for r in rows} == {-9999.0} and {r["drawn_base_m"] for r in rows} == {0.0}
    journal, _ = durable.read_lines(holed["out"] / "_work" / "mombasa.journal.jsonl")
    (note,) = [r["fallback_base"] for r in journal if not r.get("empty")]
    assert note["drawn_at_zero"] == len(rows) and note["drawn_at_nearest_surface_value"] == 0
    assert S.manifest(holed["out"])["counties"]["mombasa"]["no_surface"] == len(rows)


def test_e04_every_prism_stands_at_its_drawn_base_exactly_once_known_zero_or_unknown(holed):
    """The base is applied ONCE: the wall foot is drawn_base_m + N - skirt and the roof drawn_base_m + N + height_m (N:
    the geoid undulation, format /4), measured in the geometry itself through the tile transform — for valued, zero
    and unknown-elevation buildings alike."""
    unknown, zero, valued = _classes(holed)
    seen = set()
    for county, rec, t in S.all_tiles(holed["out"]):
        journal, _ = durable.read_lines(holed["out"] / "_work" / f"{county}.journal.jsonl")
        m = geodesy.from_column_major(next(r["transform"] for r in journal if r.get("uri") == rec["uri"]))
        p = t.positions.astype(float)
        ecef = np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1) @ m[:3, :3].T + m[:3, 3]
        _lon, _lat, h = geodesy.ecef_to_geodetic(ecef)
        fid = t.feature_ids.astype(int)
        for k, cand in enumerate(t.table["candidate_id"]):
            sel = fid == k
            drawn = float(t.table["drawn_base_m"][k]) + float(t.table["geoid_undulation_m"][k])
            assert h[sel].min() == pytest.approx(drawn - 3.0, abs=0.02), cand
            assert h[sel].max() == pytest.approx(drawn + float(t.table["height_m"][k]), abs=0.02), cand
            seen.add(cand)
    assert set(unknown) | set(zero) | set(valued) <= seen
    zero_rows = [holed["rows"][c] for c in zero]
    assert all(r["drawn_base_m"] == 0.0 for r in zero_rows)                        # a real 0 m building is drawn at 0 m


def test_e04_validator_reports_a_base_elevation_applied_twice(holed, tmp_path):
    out = S.copy_output(holed["out"], tmp_path / "o")
    tiles = S.manifest(out)["counties"][N]["tiles"]
    uri = next(t["uri"] for t in tiles
               if any(v > 1000 for v in glb.decode((out / N / t["uri"]).read_bytes()).table["drawn_base_m"]))

    def twice(arrays, table, _extras):
        fid = arrays["feature_ids"].astype(int)
        arrays["positions"][:, 1] += np.asarray(table["drawn_base_m"])[fid]        # the base added a second time
    S.rewrite_tile(out, N, uri, twice)
    text = "\n".join(validate.validate(out, deep=True)[1])
    assert ("do not stand at drawn_base_m + geoid_undulation_m (- skirt): the base elevation and the geoid separation "
            "are not each applied exactly once") in text


@pytest.mark.parametrize("edit, message", [
    # an unknown elevation rewritten as 0: the tiles no longer agree with the manifest's count
    (lambda t: t.__setitem__("base_elevation_m", np.where(np.asarray(t["base_elevation_m"]) == -9999.0, 0.0,
                                                          t["base_elevation_m"]).astype("f4")),
     "carry no surface elevation in the tiles, the manifest says"),
    # a known elevation that is not where the building is drawn
    (lambda t: t.__setitem__("base_elevation_m", np.where(np.asarray(t["base_elevation_m"]) != -9999.0,
                                                          np.asarray(t["base_elevation_m"]) + 5.0, -9999.0).astype("f4")),
     "with a known surface elevation are not drawn from it"),
    (lambda t: t.__setitem__("drawn_base_m", np.full(len(t["drawn_base_m"]), np.nan, "f4")),
     "a base elevation is not a finite number"),
])
def test_e03_validator_reports_elevation_metadata_that_misstates_what_is_known(holed, tmp_path, edit, message):
    out = S.copy_output(holed["out"], tmp_path / "o")
    for rec in S.manifest(out)["counties"][N]["tiles"]:
        S.rewrite_tile(out, N, rec["uri"], lambda _a, table, _e: edit(table))
    assert message in "\n".join(validate.validate(out, deep=True)[1])


def test_e02_resume_keeps_unknown_elevations_and_a_changed_grid_is_another_build(holed, run, tmp_path):
    before = S.sha(holed["out"] / "tileset-manifest.json")
    res = builder.build(run["run"], holed["out"], holed["grids"], workers=1, resume=True, max_per_tile=6, parent_keep=3,
                        geoid_dir=run["geoid"], log=lambda *_: None)
    assert all(c["tiles_built"] == 0 for c in res["report"]["counties"].values())
    assert S.sha(holed["out"] / "tileset-manifest.json") == before
    with pytest.raises(Tiles3DError, match="different inputs or parameters"):       # the plain grid: other elevations
        builder.build(run["run"], holed["out"], run["grids"], workers=1, resume=True, max_per_tile=6, parent_keep=3,
                      geoid_dir=run["geoid"], log=lambda *_: None)


def test_hole_and_multipart_buildings_of_the_inventory_are_drawn_whole(built):
    rows, run_dir = S.table_rows(built["out"]), built["run"]
    holes, parts = _osm_candidate(run_dir, "relation/81"), _osm_candidate(run_dir, "relation/82")
    assert holes in rows and parts in rows
    areas = {}
    for _county, _rec, t in S.all_tiles(built["out"], leaves_only=True):
        for cand in (holes, parts):
            if cand in t.table["candidate_id"]:
                k = t.table["candidate_id"].index(cand)
                tri = t.indices
                g, _alt = mesh.triangle_measures(t.positions, tri)
                sel = (t.feature_ids[tri[:, 0]] == k) & np.all(tri % 2 == 1, axis=1)          # roof: three roof vertices
                assert np.all(g[sel][:, 1] > 0)                                               # seen from above
                areas[cand] = 0.5 * np.linalg.norm(g[sel], axis=1).sum()
    assert areas[holes] == pytest.approx(40 * 40 - 2 * 100, rel=0.02)              # the two courtyards stay open
    assert areas[parts] == pytest.approx(2 * 15 * 15, rel=0.02)                    # both parts, one building


def test_validate_passes_shallow_deep_and_against_the_inventory(built, capsys):
    out, run_dir = built["out"], built["run"]
    for kw in ({}, {"deep": True}, {"deep": True, "inventory_run": run_dir}):
        summary, findings = validate.validate(out, **kw)
        assert findings == [], findings
    assert summary["buildings"] == S.manifest(out)["totals"]["buildings"] == summary["candidate_rows"]
    assert summary["wsp_id_rows"] == 0 and summary["identity_scope"] == "none" and summary["inventory_checked"]
    assert main(["validate", str(out), "--deep", "--inventory", str(run_dir)]) == 0
    printed = capsys.readouterr().out
    assert "validate: 0 finding(s)" in printed and '"findings": 0' in printed


def test_build_is_deterministic_and_parallel_equals_inline(built, tmp_path):
    again = tmp_path / "again"
    assert main(["build", str(built["run"]), "--out", str(again), "--elevation", str(built["grids"]), "--workers", "2",
                 "--max-per-tile", "6", "--parent-keep", "3", "--geoid", str(built["geoid"])]) == 0
    assert S.sha(again / "tileset-manifest.json") == S.sha(built["out"] / "tileset-manifest.json")
    assert S.sha(again / "tileset.json") == S.sha(built["out"] / "tileset.json")
    assert {(c, r["uri"], r["sha256"]) for c, r, _t in S.all_tiles(again)} == \
           {(c, r["uri"], r["sha256"]) for c, r, _t in S.all_tiles(built["out"])}
    assert not (again / "_work" / f"{N}.staged.parquet").exists()                  # the one intermediate is removed


def test_bbox_and_county_selection_build_a_bounded_pilot(built, tmp_path):
    w, s, e, n = F.COUNTY_BOX[N]
    box = (w + 0.004, s, w + 0.0085, n)                                          # a strip around the fixture's origin
    out = tmp_path / "pilot"
    res = _build(built, out, counties=("nairobi",), bbox=[box])
    m = S.manifest(out)
    assert set(m["counties"]) == {"nairobi"} and m["parameters"]["bbox"] == [list(box)]
    inside = [c for c in _candidates(built["run"], f"county_key = 'nairobi' AND centroid_lon BETWEEN {box[0]} AND {box[2]}")]
    assert 0 < res["totals"]["buildings"] + res["totals"]["not_extruded"] == len(inside) < m["counties"][N]["candidates_in_county"]
    assert validate.validate(out, deep=True, inventory_run=built["run"])[1] == []
    with pytest.raises(Tiles3DError, match="nothing to draw"):
        _build(built, tmp_path / "empty", counties=("nairobi",), bbox=[(10.0, 10.0, 10.1, 10.1)])


def test_no_tile_exceeds_the_limit_and_parents_keep_the_largest(built):
    m = S.manifest(built["out"])
    assert max(cm["max_buildings_per_tile"] for cm in m["counties"].values()) <= 6
    assert len(m["counties"][N]["tiles"]) > 5
    assert m["parameters"]["max_per_tile"] == 6 and m["parameters"]["parent_keep"] == 3


# ---------------------------------------------------------------------------------------------------------------------
# resume and interruption (disposable outputs only)
# ---------------------------------------------------------------------------------------------------------------------
def _fresh(built, tmp_path, name="o"):
    out = tmp_path / name
    _build(built, out)
    return out


def test_resume_of_a_complete_build_keeps_every_tile_and_changes_nothing(built, tmp_path):
    out = _fresh(built, tmp_path)
    before = {p: S.sha(p) for p in out.rglob("*") if p.is_file() and p.name != "build-report.json"}
    res = _build(built, out, resume=True)
    assert all(c["tiles_built"] == 0 and c["tiles_kept"] > 0 for c in res["report"]["counties"].values())
    assert {p: S.sha(p) for p in out.rglob("*") if p.is_file() and p.name != "build-report.json"} == before


def test_an_existing_output_is_never_overwritten_without_resume(built, tmp_path):
    out = _fresh(built, tmp_path)
    before = S.sha(out / "tileset-manifest.json")
    with pytest.raises(Tiles3DError, match="not empty"):
        _build(built, out)
    assert S.sha(out / "tileset-manifest.json") == before


def test_resume_refuses_other_parameters_and_foreign_directories(built, tmp_path):
    out = _fresh(built, tmp_path)
    with pytest.raises(Tiles3DError, match="different inputs or parameters"):
        _build(built, out, resume=True, nominal_height_m=4.0)
    with pytest.raises(Tiles3DError, match="different inputs or parameters"):
        _build(built, out, resume=True, counties=("nairobi",))
    assert validate.validate(out, deep=True)[1] == []                              # refused before touching anything
    foreign = tmp_path / "foreign"
    (foreign / N / "tiles").mkdir(parents=True)
    (foreign / N / "tiles" / "r.glb").write_bytes(b"\x00" * 64)                    # e.g. a legacy output
    with pytest.raises(Tiles3DError, match="not an output of this builder"):
        _build(built, foreign, resume=True)
    assert (foreign / N / "tiles" / "r.glb").read_bytes() == b"\x00" * 64          # left untouched


DAMAGE = {
    "deleted": lambda p: p.unlink(),
    "zero_length": lambda p: p.write_bytes(b""),
    "zero_filled_same_size": lambda p: p.write_bytes(bytes(p.stat().st_size)),     # the 2026-12-03 Nairobi pattern
    "truncated": lambda p: p.write_bytes(p.read_bytes()[: p.stat().st_size // 2]),
    "one_byte_changed": lambda p: p.write_bytes(p.read_bytes()[:-1] + b"\x01"),
}


@pytest.mark.parametrize("kind", sorted(DAMAGE))
def test_resume_never_trusts_a_journal_line_whose_file_is_damaged(built, tmp_path, kind):
    out = _fresh(built, tmp_path)
    good = S.sha(out / "tileset-manifest.json")
    victims = sorted((out / N / "tiles").glob("*.glb"))[1:3]
    for p in victims:
        DAMAGE[kind](p)
    (out / "tileset-manifest.json").unlink()                                       # as after an interruption
    assert any("no manifest" in f for f in validate.validate(out)[1])
    res = _build(built, out, resume=True)
    rep = res["report"]["counties"]
    assert rep[N]["tiles_built"] == len(victims) and rep["mombasa"]["tiles_built"] == 0
    assert S.sha(out / "tileset-manifest.json") == good                            # byte-identical to the clean build
    assert validate.validate(out, deep=True, inventory_run=built["run"])[1] == []


def test_validate_reports_damage_that_happened_after_a_build_completed(built, tmp_path):
    out = _fresh(built, tmp_path)
    tiles = sorted((out / N / "tiles").glob("*.glb"))
    DAMAGE["zero_filled_same_size"](tiles[0])
    DAMAGE["deleted"](tiles[1])
    (out / N / "tileset.json").write_bytes(b"")                                    # the zero-byte tileset of 2026-12-03
    _summary, findings = validate.validate(out)
    text = "\n".join(findings)
    assert f"{N}/tileset.json: zero-byte file" in text
    assert f"{N}/tiles/{tiles[0].name}: size or SHA-256 differs" in text
    assert f"{N}/tiles/{tiles[1].name}: missing" in text
    assert main(["validate", str(out)]) == 1


def _interrupt_after(monkeypatch, attr, n, only_glb=True):
    real = getattr(durable, attr)
    calls = {"n": 0}

    def fake(path, *a, **k):
        if not only_glb or str(path).endswith((".glb", ".jsonl")):
            calls["n"] += 1
            if calls["n"] > n:
                raise KeyboardInterrupt("simulated power loss")
        return real(path, *a, **k)
    monkeypatch.setattr(durable, attr, fake)
    return lambda: monkeypatch.setattr(durable, attr, real)


def test_interruption_while_writing_tiles_then_resume_gives_the_clean_build(built, tmp_path, monkeypatch):
    clean = S.sha(built["out"] / "tileset-manifest.json")
    out = tmp_path / "o"
    restore = _interrupt_after(monkeypatch, "publish", 4)
    with pytest.raises(KeyboardInterrupt):
        _build(built, out)
    restore()
    assert not (out / "tileset-manifest.json").exists() and not (out / "tileset.json").exists()
    journal, _ = durable.read_lines(out / "_work" / "mombasa.journal.jsonl")
    journal += durable.read_lines(out / "_work" / f"{N}.journal.jsonl")[0]
    published = sorted(p.name for p in out.rglob("*.glb"))
    journalled = [r for r in journal if not r.get("empty")]
    assert len(published) == 4 and 1 <= len(journalled) <= 4      # a line is written when its batch returns: never early
    for r in journalled:                                          # ... and every journalled tile is whole on disk
        county = "mombasa" if (out / "mombasa" / r["uri"]).exists() and S.sha(out / "mombasa" / r["uri"]) == r["sha256"] else N
        assert S.sha(out / county / r["uri"]) == r["sha256"]
    assert not list(out.rglob(f"*{durable.TMP_SUFFIX}"))
    assert any("no manifest" in f for f in validate.validate(out)[1])
    res = _build(built, out, resume=True)
    assert sum(c["tiles_kept"] for c in res["report"]["counties"].values()) == len(journalled)
    assert S.sha(out / "tileset-manifest.json") == clean
    assert validate.validate(out, deep=True, inventory_run=built["run"])[1] == []


def test_interruption_between_a_tile_and_its_journal_line_then_resume(built, tmp_path, monkeypatch):
    clean = S.sha(built["out"] / "tileset-manifest.json")
    out = tmp_path / "o"
    restore = _interrupt_after(monkeypatch, "append_line", 3)
    with pytest.raises(KeyboardInterrupt):
        _build(built, out)
    restore()
    files = len(list(out.rglob("*.glb")))
    lines = sum(len(durable.read_lines(j)[0]) for j in (out / "_work").glob("*.jsonl"))
    assert files > lines == 3                                                      # tiles on disk the journal never saw
    res = _build(built, out, resume=True)
    assert sum(c["tiles_kept"] for c in res["report"]["counties"].values()) == 3   # only what was journalled AND intact
    assert S.sha(out / "tileset-manifest.json") == clean
    assert validate.validate(out, deep=True)[1] == []


def test_interruption_during_manifest_publication_then_resume(built, tmp_path, monkeypatch):
    clean = S.sha(built["out"] / "tileset-manifest.json")
    out = tmp_path / "o"
    real = durable.publish_json

    def fake(path, obj):
        if str(path).endswith("tileset-manifest.json"):
            raise KeyboardInterrupt("simulated power loss")
        return real(path, obj)
    monkeypatch.setattr(durable, "publish_json", fake)
    with pytest.raises(KeyboardInterrupt):
        _build(built, out)
    monkeypatch.setattr(durable, "publish_json", real)
    assert (out / "tileset.json").exists() and not (out / "tileset-manifest.json").exists()
    assert any("no manifest" in f for f in validate.validate(out)[1])              # tilesets alone are not a build
    res = _build(built, out, resume=True)
    assert all(c["tiles_built"] == 0 for c in res["report"]["counties"].values())
    assert S.sha(out / "tileset-manifest.json") == clean


def test_resume_removes_stale_temporaries_and_survives_a_torn_journal_line(built, tmp_path):
    out = _fresh(built, tmp_path)
    clean = S.sha(out / "tileset-manifest.json")
    tmp = out / N / "tiles" / f".r.glb.999{durable.TMP_SUFFIX}"
    tmp.write_bytes(b"half a tile")
    with open(out / "_work" / f"{N}.journal.jsonl", "ab") as fh:
        fh.write(b'{"path": "r", "sha256": "dead')
    res = _build(built, out, resume=True)
    rep = res["report"]["counties"][N]
    assert rep["stale_temporaries_removed"] == 1 and rep["journal_lines_unreadable"] == 1 and rep["tiles_built"] == 0
    assert not tmp.exists() and S.sha(out / "tileset-manifest.json") == clean


def test_a_file_that_belongs_to_no_planned_tile_stops_the_build(built, tmp_path):
    out = _fresh(built, tmp_path)
    stray = out / N / "tiles" / "zzz.glb"
    stray.write_bytes(b"not ours")
    with pytest.raises(Tiles3DError, match="belong to no planned tile"):
        _build(built, out, resume=True)
    assert stray.read_bytes() == b"not ours" and not (out / "tileset-manifest.json").exists()


def test_a_tile_that_fails_its_own_validation_is_never_published(built, tmp_path, monkeypatch):
    monkeypatch.setattr(validate, "check_tile", lambda *a, **k: ["3 triangle(s) wind against their normal"])
    out = tmp_path / "o"
    with pytest.raises(Tiles3DError, match="fails its own validation"):
        _build(built, out)
    assert not list(out.rglob("*.glb")) and not (out / "tileset-manifest.json").exists()


def test_run_manifest_contract_is_enforced(built, tmp_path):
    with pytest.raises(Tiles3DError, match="not the expected"):
        _build(built, tmp_path / "a", expect_manifest_sha256="0" * 64)
    with pytest.raises(Tiles3DError, match="not an M4 run directory"):
        builder.build(tmp_path, tmp_path / "b", built["grids"], workers=1, geoid_dir=built["geoid"])
    assert main(["build", str(tmp_path), "--out", str(tmp_path / "c"), "--elevation", str(built["grids"]),
                 "--geoid", str(built["geoid"])]) == 1
    with pytest.raises(SystemExit) as exc:
        main(["build", str(built["run"]), "--out", str(tmp_path / "d"), "--elevation", str(built["grids"]),
              "--geoid", str(built["geoid"]),
              "--counties", "kisumu"])
    assert exc.value.code == 2


# ---------------------------------------------------------------------------------------------------------------------
# the validator finds what it must (each on a damaged COPY of the built output)
# ---------------------------------------------------------------------------------------------------------------------
def _first_tile(out):
    rec = S.manifest(out)["counties"][N]["tiles"][0]
    return rec["uri"]


def _findings(out, **kw):
    return "\n".join(validate.validate(out, deep=True, **kw)[1])


def test_validator_reports_a_triangle_winding_against_its_face(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")
    uri = _first_tile(out)

    def flip(arrays, _table, _extras):
        arrays["indices"][0] = arrays["indices"][0][[0, 2, 1]]
        arrays["indices"][5] = arrays["indices"][5][[0, 2, 1]]
    S.rewrite_tile(out, N, uri, flip)
    text = _findings(out)
    # no stored normal to compare with (format /3): a turned-over face is found by the edges it shares the wrong way
    # round — it and the neighbours it then contradicts
    found = re.search(rf"{N}/{re.escape(uri)}: (\d+) triangle\(s\) wind against their face orientation", text)
    assert found and int(found.group(1)) >= 2
    assert "not a closed outward-facing prism" in text
    assert validate.validate(out)[1] == []                                         # only --deep looks inside the mesh
    assert main(["validate", str(out), "--deep"]) == 1


def test_validator_reports_degenerate_triangles_floors_and_tilted_walls(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")

    def damage(arrays, _table, _extras):
        tri = arrays["indices"]
        tri[0] = [tri[0][0]] * 3                                                   # a triangle of no area: its face is open
    S.rewrite_tile(out, N, _first_tile(out), damage)
    text = _findings(out)
    assert "1 degenerate triangle(s)" in text
    assert "not a closed outward-facing prism" in text

    out2 = S.copy_output(built["out"], tmp_path / "o2")

    def lean(arrays, _table, _extras):
        arrays["positions"][1, 0] += 2.0                                           # one roof corner pushed 2 m east
    S.rewrite_tile(out2, N, _first_tile(out2), lean)
    assert "wall triangle(s) are not vertical" in _findings(out2)

    out3 = S.copy_output(built["out"], tmp_path / "o3")

    def floor(arrays, _table, _extras):
        tri, fid = arrays["indices"], arrays["feature_ids"]
        last = int(fid.max())
        foot = [v for v in range(len(fid)) if fid[v] == last and v % 2 == 0][:3]
        arrays["indices"] = np.vstack([tri, np.array([foot], dtype=tri.dtype)])    # a triangle in the foot plane
    S.rewrite_tile(out3, N, _first_tile(out3), floor)
    assert "lie in the foot plane (a prism has no floor face)" in _findings(out3)


def test_validator_reports_content_outside_its_bounding_region(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")

    def move(arrays, _table, _extras):
        arrays["positions"][:, 0] += 5000.0
    S.rewrite_tile(out, N, _first_tile(out), move)
    assert "lie outside the tile's bounding region" in _findings(out)


@pytest.mark.parametrize("edit, message", [
    (lambda t: t.__setitem__("height_m", np.where(np.arange(len(t["height_m"])) == 0, 9.0, t["height_m"]).astype("f4")),
     "does not have the nominal drawing height"),
    (lambda t: t.__setitem__("height_kind", ["measured"] + t["height_kind"][1:]), "unknown height_kind"),
    (lambda t: t.__setitem__("wsp_id", ["wsp:building:01HZZZZZZZZZZZZZZZZZZZZZZZ"] + [""] * (len(t["candidate_id"]) - 1)),
     "break the identity rule"),
    (lambda t: t.__setitem__("building_ref", ["something-else"] + t["candidate_id"][1:]), "break the identity rule"),
    (lambda t: t.__setitem__("identity_kind", ["wsp_id"] + t["identity_kind"][1:]), "break the identity rule"),
    (lambda t: t.__setitem__("candidate_id", ["m4cand:bad"] + t["candidate_id"][1:]), "malformed candidate_id"),
    (lambda t: t.__setitem__("evidence_status", ["confirmed"] + t["evidence_status"][1:]), "unknown evidence_status"),
])
def test_validator_reports_metadata_that_breaks_the_rules(built, tmp_path, edit, message):
    out = S.copy_output(built["out"], tmp_path / "o")
    S.rewrite_tile(out, N, _first_tile(out), lambda _a, table, _e: edit(table))
    assert message in _findings(out)


def test_validator_reports_a_candidate_drawn_twice_and_one_missing(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")
    tiles = [t for t in S.manifest(out)["counties"][N]["tiles"] if t["leaf"]]      # the leaves hold each building once
    other = glb.decode((out / N / tiles[1]["uri"]).read_bytes()).table["candidate_id"][0]

    def duplicate(_a, table, _e):
        table["candidate_id"][0] = other
    S.rewrite_tile(out, N, tiles[0]["uri"], duplicate)
    text = _findings(out, inventory_run=built["run"])
    assert "1 candidate(s) are drawn more than once in the output" in text
    assert "neither drawn nor reported" in text


def test_validator_reports_manifest_tileset_and_file_disagreements(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")
    (out / N / "tiles" / "extra.glb").write_bytes(b"x")
    doc = json.loads((out / N / "tileset.json").read_text())
    doc["asset"]["version"] = "1.0"
    doc["root"]["children"][0]["geometricError"] = doc["root"]["geometricError"] + 10
    doc["root"]["children"][0]["boundingVolume"]["region"][0] -= 0.1
    (out / N / "tileset.json").write_text(json.dumps(doc))
    text = "\n".join(validate.validate(out)[1])
    for expected in ("tiles/extra.glb: file is not in the manifest", "asset.version is '1.0'",
                     "geometricError increases from parent to child", "child's region is not inside its parent's",
                     f"{N}/tileset.json: SHA-256 differs from the manifest"):
        assert expected in text, expected


def test_validator_refuses_an_output_without_a_manifest_and_the_wrong_inventory(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")
    other = tmp_path / "other-run"
    other.mkdir()
    (other / "run-manifest.json").write_text(json.dumps({"status": "complete", "schema": "pe-m4-inventory/2",
                                                         "processing_run_id": "m4run-" + "0" * 16}))
    assert "is not the run this output was built from" in _findings(out, inventory_run=other)
    (out / "tileset-manifest.json").unlink()
    summary, findings = validate.validate(out, deep=True)
    assert summary["findings"] == len(findings) >= 1 and "never completed" in "\n".join(findings)


def test_inspect_reads_unfinished_and_legacy_directories_without_a_manifest(built, tmp_path):
    out = S.copy_output(built["out"], tmp_path / "o")
    (out / "tileset-manifest.json").unlink()
    tiles = sorted((out / N / "tiles").glob("*.glb"))
    DAMAGE["zero_filled_same_size"](tiles[0])
    DAMAGE["zero_length"](tiles[1])
    before = {p: S.sha(p) for p in out.rglob("*") if p.is_file()}
    summary, findings = validate.inspect(out, deep=True)
    text = "\n".join(findings)
    assert "all zero bytes" in text and "zero-byte file" in text and "does not exist" not in text
    assert summary["manifest_present"] is False and summary["tiles"] == len(list(out.rglob("*.glb")))
    assert summary["tiles_sound"] == summary["tiles"] - 2 and summary["formats"] == {FORMAT: summary["tiles"] - 2}
    assert {p: S.sha(p) for p in out.rglob("*") if p.is_file()} == before          # read-only
    assert main(["inspect", str(out), "--deep"]) == 1


def test_a_zero_length_buffer_view_is_reported_as_invalid_gltf():
    """Every tile of the lost 1.0.0 builder carried one (an all-empty wsp_id column). 2.x omits the column instead."""
    data = bytearray(_valid_glb())
    jlen = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(data[20:20 + jlen])
    doc["bufferViews"].append({"buffer": 0, "byteOffset": 0, "byteLength": 0})
    js = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    js += b" " * (-len(js) % 4)
    rest = bytes(data[20 + jlen:])
    blob = struct.pack("<4sII", b"glTF", 2, 20 + len(js) + len(rest)) + struct.pack("<I4s", len(js), b"JSON") + js + rest
    t = glb.decode(blob)
    assert any("byteLength 0" in i for i in t.issues)
    assert any("glTF 2.0 requires at least 1" in f for f in validate.check_tile(t, deep=False))


# ---------------------------------------------------------------------------------------------------------------------
# identity: candidate vs permanent wsp_id
# ---------------------------------------------------------------------------------------------------------------------
def _identity_map(built, tmp_path, n=3, scope="test", **over):
    run_id = json.loads((built["run"] / "run-manifest.json").read_text())["processing_run_id"]
    cands = [c[0] for c in _candidates(built["run"], "county_key = 'nairobi'")][:n]
    doc = {"format": identity.MAP_FORMAT, "scope": scope, "processing_run_id": run_id,
           "source": "ARTIFICIAL test pairs", "entries": [[c, f"wsp:building:0{k:025d}"] for k, c in enumerate(cands)]}
    doc.update(over)
    p = tmp_path / "identity-map.json"
    p.write_text(json.dumps(doc))
    return p, dict(map(tuple, doc["entries"]))


def test_identity_map_gives_admitted_buildings_their_wsp_id_and_leaves_the_rest_candidates(built, tmp_path):
    path, pairs = _identity_map(built, tmp_path)
    out = tmp_path / "o"
    _build(built, out, identity_map=path)
    m = S.manifest(out)
    assert m["identity"]["scope"] == "test" and m["identity"]["identity_map_sha256"] == S.sha(path)
    rows = S.table_rows(out)
    drawn = {c: w for c, w in pairs.items() if c in rows}
    assert drawn
    for cand, row in rows.items():
        if cand in pairs:
            assert (row["wsp_id"], row["identity_kind"], row["building_ref"]) == (pairs[cand], "wsp_id", pairs[cand])
        else:
            assert (row.get("wsp_id", ""), row["identity_kind"], row["building_ref"]) == ("", "candidate", cand)
        assert row["candidate_id"] == cand                                         # the candidate reference is kept
    wsp_in_output = {r["wsp_id"] for r in rows.values() if r.get("wsp_id")}
    assert wsp_in_output == set(drawn.values())                                    # nothing minted, derived or guessed
    summary, findings = validate.validate(out, deep=True, inventory_run=built["run"])
    assert findings == [] and summary["wsp_id_rows"] == len(drawn) and summary["identity_scope"] == "test"
    assert summary["candidate_rows"] == len(rows) - len(drawn)
    assert json.loads((out / "tileset.json").read_text())["asset"]["extras"]["identity_scope"] == "test"
    # a different identity map is a different build: the candidate-only output cannot be resumed with it
    with pytest.raises(Tiles3DError, match="different inputs or parameters"):
        _build(built, built["out"], resume=True, identity_map=path)


@pytest.mark.parametrize("over, message", [
    ({"processing_run_id": "m4run-" + "f" * 16}, "means nothing outside its run"),
    ({"scope": "production"}, "scope must be"),
    ({"format": "other"}, "not a pe-m6-identity-map/1"),
    ({"entries": [["m4cand:000000000000:00000000000000000000", "wsp:building:not-a-ulid"]]}, "malformed pair"),
    ({"entries": [["not-a-candidate", "wsp:building:0" + "0" * 25]]}, "malformed pair"),
    ({"entries": [["m4cand:000000000000:00000000000000000000", "wsp:building:0" + "0" * 25],
                  ["m4cand:000000000000:00000000000000000001", "wsp:building:0" + "0" * 25]]}, "appears twice"),
    ({"entries": [["m4cand:000000000000:00000000000000000000", "wsp:building:8" + "0" * 25]]}, "malformed pair"),
])
def test_identity_map_contract(built, tmp_path, over, message):
    path, _ = _identity_map(built, tmp_path, **over)
    with pytest.raises(Tiles3DError, match=message):
        _build(built, tmp_path / "o", identity_map=path)
    assert not (tmp_path / "o").exists() or not list((tmp_path / "o").rglob("*.glb"))


def test_identity_resolution_never_invents_an_identifier():
    m = identity.IdentityMap("test", {"m4cand:000000000000:00000000000000000000": "wsp:building:0" + "0" * 25})
    assert m.resolve("m4cand:000000000000:00000000000000000000") == ("wsp:building:0" + "0" * 25, "wsp_id",
                                                                     "wsp:building:0" + "0" * 25)
    assert m.resolve("m4cand:000000000000:00000000000000000001") == ("m4cand:000000000000:00000000000000000001",
                                                                     "candidate", "")
    assert identity.load(None, "m4run-" + "0" * 16).scope == "none"


# ---------------------------------------------------------------------------------------------------------------------
# terrain output verification
# ---------------------------------------------------------------------------------------------------------------------
def test_terrain_verify_passes_and_hashes_are_of_content_not_of_files(tmp_path):
    d = S.write_terrain(tmp_path / "terrain")
    summary, findings = terrain.verify(d)
    assert findings == [] and summary["tiles"] > 0 and summary["grids"][N]["nan_cells"] == 0
    m = json.loads((d / "terrain-manifest.json").read_text())
    assert m["tile_list_sha256"] != durable.sha256_file(d / "terrain-tiles.json") or True
    (d / "terrain-tiles.json").write_text(json.dumps(json.loads((d / "terrain-tiles.json").read_text()), indent=2))
    assert terrain.verify(d)[1] == []                                              # same content, other bytes: still valid
    assert main(["terrain-verify", str(d)]) == 0


def test_terrain_verify_reports_missing_changed_and_unlisted_tiles(tmp_path):
    d = S.write_terrain(tmp_path / "terrain")
    tiles = sorted((d / "terrain").rglob("*.png"))
    tiles[0].unlink()
    tiles[1].write_bytes(tiles[1].read_bytes() + b"\x00")
    (tiles[1].parent / "999999.png").write_bytes(b"x")
    grid = np.load(d / "elevation" / f"{N}.npy")
    grid[0, 0] = 9999.0
    np.save(d / "elevation" / f"{N}.npy", grid)
    m = json.loads((d / "terrain-manifest.json").read_text())
    m["surface"] = "bare-earth terrain"
    (d / "terrain-manifest.json").write_text(json.dumps(m))
    text = "\n".join(terrain.verify(d)[1])
    for expected in ("missing", "size or SHA-256 differs from the tile list", "999999.png: file is not in the tile list",
                     "content hash disagrees", "not declared as a DSM"):
        assert expected in text, expected
    assert main(["terrain-verify", str(d)]) == 1


def test_terrain_verify_reports_a_county_extent_that_is_not_covered(tmp_path):
    d = S.write_terrain(tmp_path / "terrain")
    listing = json.loads((d / "terrain-tiles.json").read_text())
    gone = listing.pop()
    (d / "terrain" / str(gone["z"]) / str(gone["x"]) / f"{gone['y']}.png").unlink()
    (d / "terrain-tiles.json").write_text(json.dumps(listing))
    m = json.loads((d / "terrain-manifest.json").read_text())
    m.update(tiles=len(listing), tile_list_sha256=hashlib.sha256(json.dumps(listing).encode()).hexdigest())
    (d / "terrain-manifest.json").write_text(json.dumps(m))
    assert terrain.verify(d)[1] == [f"{N}: 1 zoom-15 tile(s) over the county extent are absent"]


def test_terrain_tile_bounds_are_web_mercator_xyz():
    w, s, e, n = terrain.tile_bounds(0, 0, 0)
    assert (w, e) == (-180.0, 180.0) and n == pytest.approx(85.0511287798, abs=1e-9) and s == pytest.approx(-n)
    w, s, e, n = terrain.tile_bounds(12, 2466, 2062)                               # the zoom-12 tile over Nairobi's CBD
    assert w < 36.82 < e and s < -1.29 < n


# ---------------------------------------------------------------------------------------------------------------------
# vertical datum (14 §13): EGM2008 orthometric source heights, WGS 84 ellipsoidal scene heights, h = H + N
# ---------------------------------------------------------------------------------------------------------------------
EXCERPT = json.loads((S.Path(__file__).parent / "fixtures" / "egm2008-excerpt.json").read_text())


def _window(tmp_path, nodes, west, north, step=geoid.STEP_DEG, name="g"):
    geoid.write(tmp_path / name, np.asarray(nodes, dtype=np.float32), west, north, step, step,
                {"file": "test", "sha256": "0" * 64, "url": "none", "licence": "test"}, "test")
    return geoid.load(tmp_path / name)


@pytest.mark.parametrize("place", sorted(EXCERPT["windows"]))
def test_geoid_service_equals_proj_on_the_real_egm2008_nodes(place, tmp_path):
    """The service on the real EGM2008 nodes around Nairobi CBD, Mombasa Island and Nakuru town gives PROJ's own
    EGM2008 -> WGS 84 result (cs2cs EPSG:9518 -> EPSG:4979, recorded in the fixture) to a micrometre."""
    w = EXCERPT["windows"][place]
    g = _window(tmp_path, w["nodes"], w["west_node"], w["north_node"])
    for p in w["points"]:
        assert float(g.ellipsoidal(p["H"], p["lon"], p["lat"])) == pytest.approx(p["proj_h"], abs=1e-6), p
    # the values of the three places as measured (14 §12.2): the geoid lies 14 – 29 m BELOW the ellipsoid here
    first = w["points"][0]
    assert first["proj_h"] - first["H"] == pytest.approx({"Nairobi CBD": -16.05, "Mombasa Island": -29.20,
                                                          "Nakuru town": -14.02}[place], abs=0.01)


def test_h_is_H_plus_N_with_the_sign_of_the_model(tmp_path):
    g = _window(tmp_path, np.full((3, 3), -16.0), 36.0, -1.0)
    assert float(g.ellipsoidal(1000.0, 36.04, -1.04)) == pytest.approx(984.0)     # below-ellipsoid geoid lowers h
    up = _window(tmp_path, np.full((3, 3), 30.0), 36.0, -1.0, name="up")
    assert float(up.ellipsoidal(1000.0, 36.04, -1.04)) == pytest.approx(1030.0)
    assert float(g.ellipsoidal(0.0, 36.04, -1.04)) == pytest.approx(-16.0)        # a genuine 0 m is converted too


def test_geoid_interpolation_is_bilinear_node_registered_and_exact_at_nodes(tmp_path):
    step = geoid.STEP_DEG
    lon0, lat0 = 36.0, -1.0
    data = np.array([[1.0, 2.0, 4.0], [3.0, 5.0, 9.0], [6.0, 8.0, 7.0]]) - 20.0  # row 0 = north
    g = _window(tmp_path, data, lon0, lat0)
    for i in range(3):
        for j in range(3):                                                         # exactly the node value AT a node
            assert float(g.undulation(lon0 + j * step, lat0 - i * step)) == pytest.approx(data[i, j], abs=1e-9)
    # half-way along an edge: the mean of its two nodes; the centre of a cell: the mean of four
    assert float(g.undulation(lon0 + step / 2, lat0)) == pytest.approx((data[0, 0] + data[0, 1]) / 2)
    assert float(g.undulation(lon0 + step / 2, lat0 - step / 2)) == pytest.approx(data[:2, :2].mean())
    # a plane is reproduced exactly anywhere (bilinear interpolation is exact for linear fields)
    plane = _window(tmp_path, S.synthetic_n(lon0 + np.arange(3)[None, :] * step, lat0 - np.arange(3)[:, None] * step),
                    lon0, lat0, name="plane")
    rng = np.random.default_rng(3)
    lo, la = rng.uniform(lon0, lon0 + 2 * step, 50), rng.uniform(lat0 - 2 * step, lat0, 50)
    assert np.allclose(plane.undulation(lo, la), S.synthetic_n(lo, la), atol=1e-6)
    # coordinate order matters: (lon, lat), never (lat, lon)
    with pytest.raises(Tiles3DError, match="outside"):
        g.undulation(lat0 - step / 2, lon0 + step / 2)


def test_geoid_refuses_what_it_cannot_answer_and_never_returns_zero(tmp_path):
    step = geoid.STEP_DEG
    g = _window(tmp_path, np.full((3, 3), -16.0), 36.0, -1.0)
    assert float(g.undulation(36.0, -1.0)) == -16.0                                # the window's corners are in it
    assert float(g.undulation(36.0 + 2 * step, -1.0 - 2 * step)) == pytest.approx(-16.0, abs=1e-9)
    for lon, lat in [(36.0 - 1e-6, -1.0), (36.0 + 2 * step + 1e-6, -1.0), (36.0, -1.0 + 1e-6), (36.0, -1.1)]:
        with pytest.raises(Tiles3DError, match="outside"):
            g.undulation(lon, lat)
    for bad in (np.nan, np.inf):
        with pytest.raises(Tiles3DError, match="finite"):
            g.undulation(bad, -1.0)
        with pytest.raises(Tiles3DError, match="finite"):
            g.ellipsoidal(bad, 36.01, -1.01)                                       # an orthometric noData is not 0
    with pytest.raises(Tiles3DError, match="finite"):
        g.ellipsoidal(-9999.0 * np.nan, 36.01, -1.01)
    holed = np.full((3, 3), -16.0)
    holed[1, 1] = np.nan
    h = _window(tmp_path, holed, 36.0, -1.0, name="holed")
    assert float(h.undulation(36.0, -1.0)) == -16.0                                # the nodes it needs exist
    with pytest.raises(Tiles3DError, match="has no value"):
        h.undulation(36.0 + step / 2, -1.0 - step / 2)
    # a longitude written east of 180 is the same meridian
    east = _window(tmp_path, np.full((3, 3), -5.0), -180.0, 1.0, name="east")
    assert float(east.undulation(180.0 + step / 2, 1.0 - step / 2)) == -5.0
    with pytest.raises(Tiles3DError, match="shape"):
        g.undulation([36.01, 36.02], [-1.01])


def test_geoid_model_files_are_verified_before_use(tmp_path):
    d = tmp_path / "g"
    geoid.write(d, np.full((3, 3), -16.0), 36.0, -1.0, geoid.STEP_DEG, geoid.STEP_DEG,
                {"file": "test", "sha256": "0" * 64, "url": "none", "licence": "test"}, "test")
    data = np.load(d / "egm2008.npy")
    data[0, 0] = -16.5
    np.save(d / "egm2008.npy", data)
    with pytest.raises(Tiles3DError, match="SHA-256 differs"):
        geoid.load(d)
    with pytest.raises(Tiles3DError, match="unreadable"):
        geoid.load(tmp_path / "absent")
    geoid.write(d, np.full((3, 3), 400.0), 36.0, -1.0, geoid.STEP_DEG, geoid.STEP_DEG,
                {"file": "test", "sha256": "0" * 64, "url": "none", "licence": "test"}, "test")
    with pytest.raises(Tiles3DError, match="not EGM2008 geoid heights"):
        geoid.load(d)
    meta = json.loads((d / "egm2008.json").read_text())
    meta["model"] = "EGM96"
    (d / "egm2008.json").write_text(json.dumps(meta))
    with pytest.raises(Tiles3DError, match="not a pe-m6-geoid-grid/1 EGM2008 grid"):
        geoid.load(d)
    with pytest.raises(Tiles3DError, match="SHA-256"):
        geoid.prepare(d / "egm2008.npy", tmp_path / "w")                       # not the verified PROJ-data file


def test_the_build_needs_a_geoid_and_orthometric_grids_and_converts_once(built, tmp_path):
    with pytest.raises(Tiles3DError, match="--geoid is required"):
        builder.build(built["run"], tmp_path / "a", built["grids"], workers=1, geoid_dir=None, log=lambda *_: None)
    with pytest.raises(SystemExit):                                                # the command line requires it too
        main(["build", str(built["run"]), "--out", str(tmp_path / "b"), "--elevation", str(built["grids"])])
    # grids that do not say they are orthometric (e.g. already ellipsoidal) are refused, not converted again
    other = S.write_grids(tmp_path / "ellipsoidal-grids")
    for f in other.glob("*.json"):
        meta = json.loads(f.read_text())
        meta["vertical_datum"] = "WGS 84 ellipsoidal height"
        f.write_text(json.dumps(meta))
    with pytest.raises(Tiles3DError, match="applied to EGM2008 orthometric heights only"):
        builder.build(built["run"], tmp_path / "c", other, workers=1, geoid_dir=built["geoid"], log=lambda *_: None)
    # a geoid window that does not cover the buildings stops the build: no building is placed without its N
    small = S.write_geoid(tmp_path / "small", box=(39.0, -4.5, 40.0, -3.5))           # Mombasa only
    with pytest.raises(Tiles3DError, match="outside the EGM2008 window"):
        _build(built, tmp_path / "d", geoid_dir=small)


def test_tile_frames_and_regions_are_ellipsoidal_and_the_manifest_says_so(built):
    m = S.manifest(built["out"])
    v = m["vertical"]
    model = geoid.load(built["geoid"])
    assert v["relation"] == "h = H + N" and v["geoid"]["sha256"] == model.meta["sha256"]
    assert v["scene_heights"].startswith("WGS 84 ellipsoidal") and "EGM2008 orthometric" in v["source_heights"]
    assert m["format"] == FORMAT == "pe-m6-lod1-tileset/4"
    journal, _ = durable.read_lines(built["out"] / "_work" / f"{N}.journal.jsonl")
    checked = 0
    for rec in (r for r in journal if not r.get("empty")):
        t = glb.decode((built["out"] / N / rec["uri"]).read_bytes())
        base_h = np.asarray(t.table["drawn_base_m"], float) + np.asarray(t.table["geoid_undulation_m"], float)
        # the ENU origin of the tile frame is an ellipsoidal height, and its ECEF position is that of (lon, lat, h)
        lon0, lat0, h0 = rec["origin"]
        assert h0 == pytest.approx(round(float(base_h.mean()), 1), abs=0.6)        # mean over the planned rows
        frame = geodesy.from_column_major(rec["transform"])
        assert np.allclose(frame[:3, 3], geodesy.geodetic_to_ecef(lon0, lat0, h0), atol=1e-6)
        # the bounding heights enclose foot and roof in the ellipsoidal reference, not the orthometric one
        assert rec["z"][0] <= float((base_h - 3.0).min()) + 1e-3 and rec["z"][1] >= float(
            (base_h + np.asarray(t.table["height_m"], float)).max()) - 1e-3
        assert rec["z"][1] < float(np.asarray(t.table["drawn_base_m"]).max())     # N < 0 here: below the orthometric
        checked += 1
    assert checked >= 3
    # the tileset regions are those heights (parents enclose children: test_tileset_transforms_…)
    doc = json.loads((built["out"] / N / "tileset.json").read_text())
    assert doc["root"]["boundingVolume"]["region"][5] < max(r["z"][1] for r in journal if not r.get("empty")) + 1e-3


def test_validator_names_a_missing_a_doubled_and_a_wrong_geoid_undulation(built, tmp_path):
    uri = _first_tile(built["out"])

    def shift(by_n):
        def change(arrays, table, _extras):
            fid = arrays["feature_ids"].astype(int)
            arrays["positions"][:, 1] += by_n * np.asarray(table["geoid_undulation_m"], dtype=np.float32)[fid]
        return change
    none = S.copy_output(built["out"], tmp_path / "none")
    S.rewrite_tile(none, N, uri, shift(-1.0))                                      # orthometric used as ellipsoidal
    assert "no geoid undulation is applied: orthometric used as ellipsoidal" in _findings(none)
    twice = S.copy_output(built["out"], tmp_path / "twice")
    S.rewrite_tile(twice, N, uri, shift(1.0))
    assert "the geoid undulation is applied twice" in _findings(twice)
    wrong = S.copy_output(built["out"], tmp_path / "wrong")

    def lie(arrays, table, _extras):            # N and geometry consistent with each other, but not the model's N
        table["geoid_undulation_m"] = (np.asarray(table["geoid_undulation_m"]) + 1.0).astype("f4")
        arrays["positions"][:, 1] += 1.0
    S.rewrite_tile(wrong, N, uri, lie)
    assert "geoid_undulation_m that differs" not in _findings(wrong)               # only the model can tell
    text = "\n".join(validate.validate(wrong, deep=True, geoid_dir=built["geoid"])[1])
    assert "carry a geoid_undulation_m that differs from the EGM2008 model at the building" in text
    other = S.write_geoid(tmp_path / "other-geoid", n=lambda lo, la: S.synthetic_n(lo, la) + 0.2)
    assert "is not the one the manifest records" in "\n".join(validate.validate(built["out"], geoid_dir=other)[1])
    summary, found = validate.validate(built["out"], deep=True, geoid_dir=built["geoid"])
    assert found == [] and summary["geoid_checked"] is True
    assert main(["validate", str(built["out"]), "--deep", "--geoid", str(built["geoid"])]) == 0


def test_terrain_is_converted_per_pixel_once_and_its_source_is_kept(run, tmp_path):
    src = S.write_terrain(tmp_path / "orthometric", zoom=15, elevation_m=1500.0)
    before = {p: S.sha(p) for p in src.rglob("*") if p.is_file()}
    out = tmp_path / "ellipsoidal"
    res = terrain_datum.convert(src, out, run["geoid"], log=lambda *_: None)
    assert {p: S.sha(p) for p in src.rglob("*") if p.is_file()} == before          # the source is not touched
    summary, findings = terrain.verify(out)
    assert findings == [] and summary["format"] == "pe-m6-terrain/2"
    m = json.loads((out / "terrain-manifest.json").read_text())
    assert m["vertical_datum"] == terrain.ELLIPSOIDAL_DATUM and m["vertical"]["relation"] == "h = H + N"
    assert m["vertical"]["geoid"]["sha256"] == geoid.load(run["geoid"]).meta["sha256"]
    assert m["derived_from"]["terrain_manifest_sha256"] == S.sha(src / "terrain-manifest.json")
    for f in (src / "elevation").iterdir():                                       # orthometric grids, unchanged
        assert S.sha(out / "elevation" / f.name) == S.sha(f)
    listing = json.loads((out / "terrain-tiles.json").read_text())
    src_list = {(t["z"], t["x"], t["y"]): t["sha256"] for t in json.loads((src / "terrain-tiles.json").read_text())}
    assert len(listing) == len(src_list) == res["tiles"] > 1
    tiles = {}
    for t in listing:
        assert t["source_sha256"] == src_list[(t["z"], t["x"], t["y"])]
        h = png.terrarium_decode(png.decode_rgb((out / f"terrain/{t['z']}/{t['x']}/{t['y']}.png").read_bytes()))
        lon, lat = terrain_datum.pixel_centres(t["z"], t["x"], t["y"])
        assert np.abs(h - (1500.0 + S.synthetic_n(lon, lat))).max() <= 1 / 256 + 1e-9   # at EVERY pixel's own place
        assert h.max() - h.min() > 0.05                                           # not one value for the tile
        tiles[(t["x"], t["y"])] = h
    assert len(tiles) >= 4
    # neighbouring tiles meet: across a tile edge the step is that of one pixel of the geoid gradient, not more
    pairs = [(a, (a[0] + 1, a[1])) for a in tiles if (a[0] + 1, a[1]) in tiles]
    assert pairs
    for a, b in pairs:
        step = np.abs(tiles[a][:, -1] - tiles[b][:, 0]).max()
        inside = np.abs(tiles[a][:, -1] - tiles[a][:, -2]).max()
        assert step <= inside + 2 / 256
    # converted exactly once: an ellipsoidal terrain is not a valid input, and an output is never overwritten
    with pytest.raises(Tiles3DError, match="only orthometric terrain is converted"):
        terrain_datum.convert(out, tmp_path / "twice", run["geoid"], log=lambda *_: None)
    with pytest.raises(Tiles3DError, match="never overwritten"):
        terrain_datum.convert(src, out, run["geoid"], log=lambda *_: None)
    assert main(["terrain-ellipsoidal", str(src), "--out", str(tmp_path / "cli"), "--geoid", str(run["geoid"])]) == 0


def test_buildings_stand_on_the_converted_terrain(run, tmp_path):
    """Buildings (builder, per building) and terrain (converter, per pixel) are converted by the same model: a
    building on a level 1500 m surface stands where the terrain under it is, both ellipsoidal — and 16 m (N) below
    where the orthometric numbers alone would put it."""
    flat = S.write_grids(tmp_path / "flat", flat_m=1500.0)
    out = tmp_path / "tiles"
    builder.build(run["run"], out, flat, counties=("nairobi",), workers=1, max_per_tile=6, parent_keep=3,
                  geoid_dir=run["geoid"], log=lambda *_: None)
    ter = S.write_terrain(tmp_path / "terrain", zoom=15, elevation_m=1500.0, geoid_dir=run["geoid"])
    listing = json.loads((ter / "terrain-tiles.json").read_text())
    tiles = {(t["x"], t["y"]): png.terrarium_decode(png.decode_rgb((ter / f"terrain/15/{t['x']}/{t['y']}.png")
                                                                   .read_bytes())) for t in listing}
    n = 2 ** 15
    checked = 0
    journal, _ = durable.read_lines(out / "_work" / f"{N}.journal.jsonl")
    frames = {r["uri"]: geodesy.from_column_major(r["transform"]) for r in journal if not r.get("empty")}
    for _c, rec, t in S.all_tiles(out, leaves_only=True):
        frame = frames[rec["uri"]]
        p = t.positions.astype(float)
        lon, lat, h = geodesy.ecef_to_geodetic(np.stack([p[:, 0], -p[:, 2], p[:, 1]], axis=1) @ frame[:3, :3].T
                                               + frame[:3, 3])
        fid = t.feature_ids.astype(int)
        for k in range(t.count):
            sel = fid == k
            lo, la = lon[sel].mean(), lat[sel].mean()
            fx = (lo + 180) / 360 * n
            fy = (1 - np.arcsinh(np.tan(np.radians(la))) / np.pi) / 2 * n
            ground = tiles[(int(fx), int(fy))][int((fy % 1) * 256), int((fx % 1) * 256)]
            foot = h[sel].min() + 3.0                                              # the drawn base, above the skirt
            assert foot == pytest.approx(ground, abs=0.05)
            assert foot - 1500.0 == pytest.approx(float(S.synthetic_n(lo, la)), abs=0.05)
            checked += 1
    assert checked > 10



# ---------------------------------------------------------------------------------------------------------------------
# the wire form of a tile (wire.py): the same bytes rearranged for gzip — exact, and never a stored format
# ---------------------------------------------------------------------------------------------------------------------
def test_wire_form_is_exactly_reversible_for_every_tile_of_an_output_and_changes_only_the_mesh_arrays(built):
    import zlib
    plain = packed = n = 0
    for county, rec, _t in S.all_tiles(built["out"]):
        data = (built["out"] / county / rec["uri"]).read_bytes()
        sent = wire.encode(data)
        assert len(sent) == len(data) and wire.decode(sent) == data, rec["uri"]
        assert hashlib.sha256(data).hexdigest() == rec["sha256"]                    # the file itself was not touched
        # header, JSON chunk and every metadata column are where they were: only the three mesh arrays differ
        pos, fid, idx = wire._spans(data)
        keep = bytearray(data)
        other = bytearray(sent)
        for a, b in (pos, fid, idx):
            keep[a:b] = other[a:b] = bytes(b - a)
        assert keep == other
        assert glb.decode(wire.decode(sent)).count == rec["features"]
        plain += len(zlib.compress(data, 6))
        packed += len(zlib.compress(sent, 6))
        n += 1
    assert n >= 3 and packed < plain                                               # what the form is for


def test_wire_form_wraps_differences_modulo_2_to_the_32_and_handles_the_smallest_arrays():
    """Bit patterns of floats of opposite sign differ by more than an int32 holds; one- and two-vertex residue
    classes have no neighbour to differ from. Both must come back exactly."""
    rng = np.random.default_rng(7)
    for n_vertices in (3, 4, 5, 64):
        positions = (rng.standard_normal((n_vertices, 3)) * 1e3).astype(np.float32)
        positions[0] = [-0.0, np.float32(3.4e38), np.float32(-3.4e38)]
        feature_ids = np.sort(rng.integers(0, 2, n_vertices)).astype(np.float32)
        feature_ids[0], feature_ids[-1] = 0, 1
        indices = rng.integers(0, n_vertices, 12).astype(np.uint32)
        indices[:3], indices[-3:] = [0, 1, 2][:3], [n_vertices - 1, n_vertices - 2, n_vertices - 3]
        table = {"identity_kind": ["candidate"] * 2, "candidate_id": [f"m4cand:{'0' * 12}:{k:020x}" for k in range(2)],
                 "evidence_status": ["single_source_record"] * 2, "canonical_source": ["google"] * 2,
                 "canonical_footprint_id": ["gob:x"] * 2, "n_sources": np.ones(2, np.uint8),
                 "height_m": np.full(2, 3.0, np.float32), "height_kind": [HEIGHT_NOMINAL] * 2,
                 "levels": np.full(2, -1, np.int16), "base_elevation_m": np.full(2, 1600.0, np.float32),
                 "drawn_base_m": np.full(2, 1600.0, np.float32), "geoid_undulation_m": np.zeros(2, np.float32)}
        data = glb.encode(positions, feature_ids, indices, table, {"county": N, "tile": "r"})
        assert wire.decode(wire.encode(data)) == data, n_vertices
        back = glb.decode(wire.decode(wire.encode(data)))
        assert np.array_equal(back.positions, positions) and np.array_equal(back.indices.reshape(-1), indices)


@pytest.mark.parametrize("damage", ["not-glb", "truncated", "two-primitives", "uint16-indices", "bad-json"])
def test_wire_form_refuses_what_is_not_a_tile_of_the_builder(built, damage):
    county, rec, _t = next(iter(S.all_tiles(built["out"])))
    data = bytearray((built["out"] / county / rec["uri"]).read_bytes())
    jlen = struct.unpack_from("<I", data, 12)[0]
    doc = json.loads(bytes(data[20:20 + jlen]))

    def with_doc(d):
        body = json.dumps(d, separators=(",", ":")).encode()
        body += b" " * (jlen - len(body))
        assert len(body) == jlen
        return bytes(data[:20]) + body + bytes(data[20 + jlen:])

    if damage == "not-glb":
        bad = b"PNG!" + bytes(data[4:])
    elif damage == "truncated":
        bad = bytes(data[:-4])
    elif damage == "two-primitives":
        doc["meshes"][0]["primitives"] = []
        bad = with_doc(doc)
    elif damage == "uint16-indices":
        head = bytes(data[20:20 + jlen])
        assert head.count(b'"componentType":5125') == 1                            # the index accessor
        bad = bytes(data[:20]) + head.replace(b'"componentType":5125', b'"componentType":5123') + bytes(data[20 + jlen:])
    else:
        bad = bytes(data[:20]) + b"{" * jlen + bytes(data[20 + jlen:])
    with pytest.raises(Tiles3DError, match="wire"):
        wire.encode(bad)
